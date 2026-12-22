#!/usr/bin/env python3
"""Reproducible zero-dependency performance benchmark harness for LocezOS.

Runs 4 isolated, read-only suites against a synthetic split-garden fixture in a temporary
directory (never mutates the repository, /etc, or the user's real garden):
  1. e2e        : End-to-end CLI subprocess wall times (median / p95 / min / max)
  2. importtime : `python3 -X importtime` cold import cost & heavy-module audit
  3. inproc     : In-process wall/CPU + `sys.addaudithook` open/scandir/fork counters
  4. tui        : Headless MixStudioApp init, 100-frame render loop per tab, and pad/clip

Usage:
  PYTHONPATH=src python3 tests/bench_perf.py [--runs 5] [--only e2e,inproc]
  PYTHONPATH=src python3 tests/bench_perf.py --runs 5 --save /tmp/before.json
  PYTHONPATH=src python3 tests/bench_perf.py --runs 5 --compare /tmp/before.json --fail-pct 15
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import curses
import importlib
import io
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
BIN_PATH = REPO_ROOT / "bin" / "locezos"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

ALL_SUITES = ("e2e", "importtime", "inproc", "tui")
HEAVY_STDLIB_AND_DEPS = (
    "argparse",
    "concurrent.futures",
    "curses",
    "dataclasses",
    "difflib",
    "pathlib",
    "portage",
    "socket",
    "urllib.request",
    "xml.etree.ElementTree",
)

# ---------------------------------------------------------------------------
# Process-wide audit hook & subprocess tracer (enabled strictly during inproc)
# ---------------------------------------------------------------------------

_AUDIT_ON = False
_AUDIT_COUNTS: collections.Counter[str] = collections.Counter()
_TRACED_SUBPROCS: list[tuple[list[str], float]] = []
_ORIG_SUBPROCESS_RUN = subprocess.run


def _wrapped_subprocess_run(cmd, *args, **kwargs):
    if not _AUDIT_ON:
        return _ORIG_SUBPROCESS_RUN(cmd, *args, **kwargs)
    t0 = time.perf_counter()
    try:
        return _ORIG_SUBPROCESS_RUN(cmd, *args, **kwargs)
    finally:
        dt = (time.perf_counter() - t0) * 1000.0
        argv = [str(x) for x in cmd] if isinstance(cmd, (list, tuple)) else [str(cmd)]
        _TRACED_SUBPROCS.append((argv, round(dt, 2)))


def _audit_hook(event: str, _args: tuple) -> None:
    if not _AUDIT_ON:
        return
    if event in ("open", "os.scandir", "os.listdir", "subprocess.Popen"):
        _AUDIT_COUNTS[event] += 1


subprocess.run = _wrapped_subprocess_run  # type: ignore[assignment]
sys.addaudithook(_audit_hook)


# ---------------------------------------------------------------------------
# Deterministic isolated split-garden fixture
# ---------------------------------------------------------------------------

def build_bench_garden(garden: Path) -> str:
    """Create a realistic split-garden fixture in `garden` exercising all layers & mixins."""
    host = "benchbox"
    for sub in (
        "metadata",
        "profiles/mixins",
        f"profiles/hosts/{host}",
        "hosts/common/repos.conf",
        "hosts/common/etc",
        f"hosts/{host}/repos.conf",
        f"hosts/{host}/binrepos.conf",
        f"hosts/{host}/package.use",
        f"hosts/{host}/package.accept_keywords",
        f"hosts/{host}/package.mask",
        f"hosts/{host}/package.env",
        f"hosts/{host}/env",
        f"hosts/{host}/etc",
        "plugins",
    ):
        (garden / sub).mkdir(parents=True, exist_ok=True)

    (garden / "metadata" / "layout.conf").write_text(
        "masters = gentoo locezos\nprofile-formats = portage-2 profile-set\n",
        encoding="utf-8",
    )
    (garden / "profiles" / "repo_name").write_text("bench-blooms\n", encoding="utf-8")
    (garden / "profiles" / "profiles.desc").write_text(f"amd64 hosts/{host} exp\n", encoding="utf-8")

    prof = garden / "profiles" / "hosts" / host
    (prof / "parent").write_text(
        "\n".join([
            "gentoo:default/linux/amd64/23.0/desktop/plasma/systemd",
            "locezos:mixins/binpkg",
            "locezos:mixins/base",
            "locezos:mixins/tools",
            "locezos:mixins/dev",
            "locezos:mixins/desktop-plasma",
            "locezos:mixins/media",
            "locezos:mixins/hardening",
            "locezos:mixins/containers",
            "locezos:mixins/tsshd",
            "locezos:mixins/gaming",
        ]) + "\n",
        encoding="utf-8",
    )
    (prof / "make.defaults").write_text(
        'CPU_FLAGS_X86="aes avx avx2"\nVIDEO_CARDS="-* amdgpu radeonsi"\n',
        encoding="utf-8",
    )
    (prof / "packages").write_text(
        "# Host packages\n-net-misc/telnet-bsd\napp-misc/fastfetch\nmedia-video/mpv\n",
        encoding="utf-8",
    )
    (prof / "package.use").write_text(
        "# Host USE\nmedia-video/mpv -dvd vaapi vulkan\n",
        encoding="utf-8",
    )

    hdir = garden / "hosts" / host
    (hdir / "make.conf").write_text('COMMON_FLAGS="-O2 -pipe"\n', encoding="utf-8")
    (hdir / "host.toml").write_text(
        "[network]\nssh_port = 2222\nopen_tcp_ports = [80, 443]\nopen_udp_ports = [51820]\n",
        encoding="utf-8",
    )
    (hdir / "services").write_text("# Host services\nsshd.service\n", encoding="utf-8")
    (hdir / "user-services").write_text("# User services\npipewire.service\n", encoding="utf-8")
    (hdir / "eselect").write_text("editor /usr/bin/vim\n", encoding="utf-8")
    (hdir / "binrepos.conf" / "gentoobinhost.conf").write_text(
        "[gentoobinhost]\nsync-uri = https://distfiles.gentoo.org/releases/amd64/binpackages/23.0/x86-64-v3/\n",
        encoding="utf-8",
    )
    (hdir / "repos.conf" / "guru.conf").write_text(
        "[guru]\nlocation = /var/db/repos/guru\nsync-type = git\nsync-uri = https://github.com/gentoo-mirror/guru.git\n",
        encoding="utf-8",
    )
    (hdir / "package.accept_keywords" / "00-overlays").write_text(
        "# Overlays\n*/*::locez ~amd64\n",
        encoding="utf-8",
    )
    (hdir / "package.accept_keywords" / "zz-autounmask").write_text("# inbox\n", encoding="utf-8")
    (hdir / "package.use" / "zz-autounmask").write_text("# inbox\n", encoding="utf-8")
    (hdir / "etc" / "motd").write_text("Welcome to benchbox\n", encoding="utf-8")

    _ORIG_SUBPROCESS_RUN(["git", "-C", str(garden), "init", "-q", "-b", "main"], check=True)
    _ORIG_SUBPROCESS_RUN(["git", "-C", str(garden), "config", "user.email", "bench@example.com"], check=True)
    _ORIG_SUBPROCESS_RUN(["git", "-C", str(garden), "config", "user.name", "Bench"], check=True)
    _ORIG_SUBPROCESS_RUN(["git", "-C", str(garden), "add", "."], check=True)
    _ORIG_SUBPROCESS_RUN(
        ["git", "-C", str(garden), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init"],
        check=True,
    )
    return host


# ---------------------------------------------------------------------------
# Suite 1: End-to-End CLI Subprocess Wall Times
# ---------------------------------------------------------------------------

def _p95(samples: list[float]) -> float:
    s = sorted(samples)
    idx = min(len(s) - 1, max(0, int(0.95 * (len(s) - 1) + 0.9999)))
    return s[idx]


def _bench_subprocess(argv: list[str], runs: int) -> dict[str, object]:
    cp0 = _ORIG_SUBPROCESS_RUN(argv, capture_output=True, text=True)
    rc = cp0.returncode
    out_bytes = len(cp0.stdout.encode("utf-8"))
    samples: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        cp = _ORIG_SUBPROCESS_RUN(argv, capture_output=True, text=True)
        samples.append((time.perf_counter() - t0) * 1000.0)
        rc = cp.returncode
        out_bytes = len(cp.stdout.encode("utf-8"))
    return {
        "median_ms": round(statistics.median(samples), 2),
        "p95_ms": round(_p95(samples), 2),
        "min_ms": round(min(samples), 2),
        "max_ms": round(max(samples), 2),
        "rc": rc,
        "stdout_bytes": out_bytes,
    }


def run_e2e_suite(garden: Path, host: str, runs: int) -> dict[str, dict[str, object]]:
    gargs = ["--garden", str(garden), "--host", host]
    b = str(BIN_PATH)
    cases: list[tuple[str, list[str]]] = [
        ("python3_floor", [sys.executable, "-c", ""]),
        ("python3_nosite_floor", [sys.executable, "-S", "-c", ""]),
        ("cli_help", [b, "--help"]),
        ("cli_version", [b, "--version"]),
        ("complete_top", [b, "__complete", "fish", "", "--"]),
        ("complete_seed_host_flags", [b, "__complete", "fish", "--", "--", "seed", "host"]),
        ("complete_mix_add_empty", [b, "__complete", "fish", "", "--", *gargs, "mix", "add"]),
        ("complete_mix_add_short", [b, "__complete", "fish", "mp", "--", *gargs, "mix", "add"]),
        ("complete_mix_add_catpkg", [b, "__complete", "fish", "media-video/m", "--", *gargs, "mix", "add"]),
        ("complete_mix_add_overlay", [b, "__complete", "fish", "media-video/mpv::", "--", *gargs, "mix", "add"]),
        ("complete_mix_rm", [b, "__complete", "fish", "", "--", *gargs, "mix", "rm"]),
        ("complete_mix_use_pos", [b, "__complete", "fish", "", "--", *gargs, "mix", "use", "media-video/mpv"]),
        ("complete_mix_use_neg", [b, "__complete", "fish", "-d", "--", *gargs, "mix", "use", "media-video/mpv"]),
        ("complete_mix_service_sys", [b, "__complete", "fish", "", "--", *gargs, "mix", "service", "enable"]),
        ("complete_mix_service_user", [b, "__complete", "fish", "", "--", *gargs, "mix", "service", "enable", "--user"]),
        ("complete_mix_overlay_add", [b, "__complete", "fish", "", "--", *gargs, "mix", "overlay", "add"]),
        ("cmd_status_probe_json", [b, "status", "probe", "--json"]),
        ("cmd_mix_list", [b, "--garden", str(garden), "mix", "list"]),
        ("cmd_doctor_lint_strict", [b, "--garden", str(garden), "doctor", "lint", "--strict"]),
        ("cmd_mix_show", [b, *gargs, "mix", "show"]),
        ("cmd_mix_inspect", [b, *gargs, "mix", "inspect", "desktop-plasma"]),
        ("cmd_mix_search", [b, *gargs, "mix", "search", "mpv"]),
        ("cmd_bloom_portage_dry", [b, *gargs, "bloom", "portage", "--dry-run"]),
        ("cmd_bloom_etc_dry", [b, *gargs, "bloom", "etc", "--dry-run"]),
        ("cmd_bloom_services_dry", [b, *gargs, "bloom", "services", "--dry-run"]),
        ("cmd_bloom_all_dry", [b, *gargs, "bloom", "--dry-run"]),
        ("cmd_status", [b, *gargs, "status"]),
        ("cmd_status_json", [b, *gargs, "status", "--json"]),
        ("cmd_card_json", [b, *gargs, "card", "--json"]),
        ("cmd_doctor_json", [b, *gargs, "doctor", "--json"]),
        ("cmd_doctor_verify_json", [b, *gargs, "doctor", "verify", "--json"]),
        ("cmd_status_context_json", [b, *gargs, "status", "context", "--json"]),
        ("cmd_status_context_fast_json", [b, *gargs, "status", "context", "--json", "--no-doctor", "--no-probe"]),
        ("cmd_unknown_plugin", [b, *gargs, "nonexistent-cmd-xyz"]),
    ]
    return {key: _bench_subprocess(cmd, runs) for key, cmd in cases}


# ---------------------------------------------------------------------------
# Suite 2: `python3 -X importtime` Cold Import Analysis
# ---------------------------------------------------------------------------

def _parse_importtime(stderr: str) -> tuple[float, list[tuple[float, float, str]], list[str]]:
    rows: list[tuple[float, float, str]] = []
    loaded: set[str] = set()
    top_level_us = 0
    for line in stderr.splitlines():
        if not line.startswith("import time:"):
            continue
        rest = line[len("import time:"):].strip()
        parts = [p.strip() for p in rest.split("|")]
        if len(parts) != 3 or not parts[0].isdigit():
            continue
        self_us = int(parts[0])
        cum_us = int(parts[1])
        mod = parts[2].strip()
        loaded.add(mod)
        rows.append((round(cum_us / 1000.0, 2), round(self_us / 1000.0, 2), mod))
        if not parts[2].startswith(" "):
            top_level_us += cum_us
    top = sorted(rows, key=lambda r: r[0], reverse=True)[:8]
    heavy = sorted(m for m in HEAVY_STDLIB_AND_DEPS if m in loaded)
    return round(top_level_us / 1000.0, 2), top, heavy


def _bench_importtime(cmd: list[str], env: dict[str, str], runs: int) -> dict[str, object]:
    _ORIG_SUBPROCESS_RUN(cmd, capture_output=True, text=True, env=env)
    walls: list[float] = []
    totals: list[float] = []
    last_top: list[tuple[float, float, str]] = []
    last_heavy: list[str] = []
    for _ in range(max(1, min(runs, 3))):
        t0 = time.perf_counter()
        cp = _ORIG_SUBPROCESS_RUN(cmd, capture_output=True, text=True, env=env)
        walls.append((time.perf_counter() - t0) * 1000.0)
        tot, top, heavy = _parse_importtime(cp.stderr)
        totals.append(tot)
        last_top = top
        last_heavy = heavy
    return {
        "wall_ms": round(statistics.median(walls), 2),
        "min_ms": round(min(walls), 2),
        "import_total_ms": round(statistics.median(totals), 2),
        "loaded_heavy": last_heavy,
        "top_imports": last_top,
    }


def run_importtime_suite(runs: int) -> dict[str, dict[str, object]]:
    env = {**os.environ, "PYTHONPATH": str(SRC_DIR)}
    complete_mod = "locezos.complete_engine" if (SRC_DIR / "locezos" / "complete_engine.py").is_file() else "locezos.completions"
    b = str(BIN_PATH)
    cases: list[tuple[str, list[str]]] = [
        ("bin_help", [sys.executable, "-X", "importtime", b, "--help"]),
        ("bin_version", [sys.executable, "-X", "importtime", b, "--version"]),
        ("bin_complete_top", [sys.executable, "-X", "importtime", b, "__complete", "fish", "", "--"]),
        ("mod_cli", [sys.executable, "-X", "importtime", "-c", "import locezos.cli"]),
        ("mod_complete", [sys.executable, "-X", "importtime", "-c", f"import {complete_mod}"]),
        ("mod_mix_tui", [sys.executable, "-X", "importtime", "-c", "import locezos.mix_tui"]),
        ("mod_ai", [sys.executable, "-X", "importtime", "-c", "import locezos.ai"]),
    ]
    return {key: _bench_importtime(cmd, env, runs) for key, cmd in cases}


# ---------------------------------------------------------------------------
# Suite 3: In-Process Wall / CPU / Audit-Hook FS & Subprocess Counters
# ---------------------------------------------------------------------------

def _optional_module(name: str):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError:
        return None


def _measure_inproc(fn, repeats: int = 3) -> dict[str, object]:
    global _AUDIT_ON
    # Warmup call so lazy stdlib/filesystem caches are hot before timed repeats
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        fn()

    walls: list[float] = []
    cpus: list[float] = []
    opens = 0
    scans = 0
    forks = 0
    subprocs: list[tuple[list[str], float]] = []

    for idx in range(repeats):
        _AUDIT_COUNTS.clear()
        _TRACED_SUBPROCS.clear()
        buf_out, buf_err = io.StringIO(), io.StringIO()
        t0 = time.perf_counter()
        c0 = time.process_time()
        _AUDIT_ON = True
        try:
            with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
                fn()
        finally:
            _AUDIT_ON = False
        walls.append((time.perf_counter() - t0) * 1000.0)
        cpus.append((time.process_time() - c0) * 1000.0)
        if idx == repeats - 1:
            opens = _AUDIT_COUNTS["open"]
            scans = _AUDIT_COUNTS["os.scandir"] + _AUDIT_COUNTS["os.listdir"]
            forks = _AUDIT_COUNTS["subprocess.Popen"]
            subprocs = list(_TRACED_SUBPROCS)

    return {
        "median_ms": round(statistics.median(walls), 2),
        "min_ms": round(min(walls), 2),
        "cpu_ms": round(statistics.median(cpus), 2),
        "opens": opens,
        "scandirs": scans,
        "forks": forks,
        "subprocs": [(c[:4], ms) for c, ms in subprocs],
    }


def run_inproc_suite(garden: Path, host: str, runs: int) -> dict[str, dict[str, object]]:
    from locezos import ai, cli, config, doctor, draft, hardware, layers, mix_ops, mix_tui, mixins, plugins, portage, system
    from locezos.context import Context

    comp_mod = _optional_module("locezos.complete_engine") or importlib.import_module("locezos.completions")
    ctx = Context(REPO_ROOT.resolve(), garden.resolve())
    spec = system.resolve_host(ctx, host)

    scan_etc_fn = getattr(doctor, "scan_etc_cfg_protect", None) or (lambda p: system.scan_cfg_protect(p, limit=20))
    list_units_fn = getattr(mix_ops, "list_installed_units", None) or getattr(system, "list_systemd_units")

    # Warm Portage API once if available so warm inproc metrics are repeatable (cold cost lives in e2e)
    with contextlib.suppress(Exception):
        portage.load_profile_and_world(ctx)

    fast_reps = max(3, runs) if runs >= 3 else runs
    slow_reps = 3 if runs >= 3 else runs
    ops: list[tuple[str, object, int]] = [
        ("build_parser", lambda: cli.build_parser(), fast_reps),
        ("find_plugin_miss", lambda: plugins.find_plugin(ctx, "nonexistent-xyz"), fast_reps),
        ("locezos_version", lambda: config.locezos_version(ctx.framework_root), fast_reps),
        ("discover_mixins_split", lambda: mixins.discover_mixins_split(ctx), fast_reps),
        ("lint_repo_upstream", lambda: mixins.lint_repo(ctx, ctx.framework_root, is_upstream=True), fast_reps),
        ("lint_repo_garden", lambda: mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), fast_reps),
        ("probe_hardware", lambda: hardware.probe_hardware("amd64"), fast_reps),
        ("render_etc_map", lambda: system.render_etc_map(ctx, spec), fast_reps),
        ("plan_etc", lambda: layers.plan_etc(ctx, spec), fast_reps),
        ("plan_portage", lambda: portage.plan_portage(ctx, spec), fast_reps),
        ("inspect_services", lambda: layers.inspect_services(spec), fast_reps),
        ("inspect_eselect", lambda: layers.inspect_eselect(spec), fast_reps),
        ("inspect_kernel", lambda: layers.inspect_kernel(ctx, spec), fast_reps),
        ("load_profile_and_world", lambda: portage.load_profile_and_world(ctx), slow_reps),
        ("preserved_rebuild_atoms", lambda: portage.preserved_rebuild_atoms(), slow_reps),
        ("query_use_mpv", lambda: portage.query_package_use_flags("media-video/mpv"), slow_reps),
        ("query_use_ffmpeg", lambda: portage.query_package_use_flags("media-video/ffmpeg"), slow_reps),
        ("scan_cfg_protect_etc", lambda: scan_etc_fn(Path("/etc")), fast_reps),
        ("run_doctor_checks", lambda: doctor.run_doctor_checks(ctx, spec), slow_reps),
        ("collect_card_data", lambda: layers.collect_card_data(ctx, host), slow_reps),
        ("collect_context_full", lambda: ai.collect_context_snapshot(ctx, spec, include_doctor=True, probe_local=True), slow_reps),
        ("run_verify", lambda: ai.run_verify(ctx, spec), slow_reps),
        ("package_to_mixins_map", lambda: mix_ops.package_to_mixins_map(ctx), fast_reps),
        ("search_packages_mpv", lambda: mix_ops.search_packages(ctx, "mpv"), fast_reps),
        ("load_overlay_registry", lambda: mix_ops.load_overlay_registry(), fast_reps),
        ("list_units_sys", lambda: list_units_fn(user=False), fast_reps),
        ("list_units_user", lambda: list_units_fn(user=True), fast_reps),
        ("draft_load", lambda: draft.HostDraft.load(ctx, spec), fast_reps),
        ("tui_init", lambda: mix_tui.MixStudioApp(ctx, spec), fast_reps),
        ("complete_top", lambda: comp_mod.compute_completions([], "", framework_root=ctx.framework_root, garden_root=ctx.garden_root), fast_reps),
        ("complete_seed_host_flags", lambda: comp_mod.compute_completions(["seed", "host"], "--", framework_root=ctx.framework_root, garden_root=ctx.garden_root), fast_reps),
        ("complete_mix_add_empty", lambda: comp_mod.compute_completions(["--host", host, "mix", "add"], "", framework_root=ctx.framework_root, garden_root=ctx.garden_root), fast_reps),
        ("complete_mix_add_short", lambda: comp_mod.compute_completions(["--host", host, "mix", "add"], "mp", framework_root=ctx.framework_root, garden_root=ctx.garden_root), fast_reps),
        ("complete_mix_add_catpkg", lambda: comp_mod.compute_completions(["--host", host, "mix", "add"], "media-video/m", framework_root=ctx.framework_root, garden_root=ctx.garden_root), fast_reps),
        ("complete_mix_add_overlay", lambda: comp_mod.compute_completions(["--host", host, "mix", "add"], "media-video/mpv::", framework_root=ctx.framework_root, garden_root=ctx.garden_root), fast_reps),
        ("complete_mix_use_mpv", lambda: comp_mod.compute_completions(["--host", host, "mix", "use", "media-video/mpv"], "", framework_root=ctx.framework_root, garden_root=ctx.garden_root), slow_reps),
        ("complete_mix_service_sys", lambda: comp_mod.compute_completions(["--host", host, "mix", "service", "enable"], "", framework_root=ctx.framework_root, garden_root=ctx.garden_root), fast_reps),
        ("complete_mix_overlay_add", lambda: comp_mod.compute_completions(["--host", host, "mix", "overlay", "add"], "", framework_root=ctx.framework_root, garden_root=ctx.garden_root), fast_reps),
    ]
    return {name: _measure_inproc(fn, repeats=reps) for name, fn, reps in ops}


# ---------------------------------------------------------------------------
# Suite 4: Headless TUI Render & Width Helpers Benchmark
# ---------------------------------------------------------------------------

class _MockWin:
    def __init__(self, rows: int = 40, cols: int = 120) -> None:
        self.rows = rows
        self.cols = cols

    def getmaxyx(self) -> tuple[int, int]:
        return self.rows, self.cols

    def erase(self) -> None:
        pass

    def refresh(self) -> None:
        pass

    def addstr(self, _y: int, _x: int, _text: str, _attr: int = 0) -> None:
        pass


def run_tui_suite(garden: Path, host: str, runs: int) -> dict[str, dict[str, object]]:
    from locezos import draft, mix_tui, system
    from locezos.context import Context

    modals = _optional_module("locezos.mix_tui_modals") or mix_tui
    ctx = Context(REPO_ROOT.resolve(), garden.resolve())
    spec = system.resolve_host(ctx, host)
    reps = max(1, min(runs, 3))
    out: dict[str, dict[str, object]] = {}

    for label, fn in (
        ("draft_load", lambda: draft.HostDraft.load(ctx, spec)),
        ("tui_init", lambda: mix_tui.MixStudioApp(ctx, spec)),
    ):
        fn()
        ts = []
        for _ in range(reps):
            t0 = time.perf_counter()
            fn()
            ts.append((time.perf_counter() - t0) * 1000.0)
        out[label] = {"median_ms": round(statistics.median(ts), 2), "min_ms": round(min(ts), 2)}

    app = mix_tui.MixStudioApp(ctx, spec)
    win = _MockWin(40, 120)
    orig_cp = curses.color_pair
    curses.color_pair = lambda n: n  # type: ignore[assignment]
    try:
        for tab_i, tab_name in enumerate(mix_tui.TABS):
            app._switch_tab(tab_i)
            ts = []
            n_items = 0
            for _ in range(reps):
                t0 = time.perf_counter()
                for frame in range(100):
                    items = app._current_items()
                    n_items = len(items)
                    app.cursor = frame % max(1, n_items)
                    app._draw(win, items)
                ts.append((time.perf_counter() - t0) * 1000.0)
            med = round(statistics.median(ts), 2)
            key = f"tab{tab_i}_{tab_name.lower().replace(' ', '_')}_100f"
            out[key] = {"median_ms": med, "min_ms": round(min(ts), 2), "per_frame_ms": round(med / 100.0, 3), "items": n_items}
    finally:
        curses.color_pair = orig_cp  # type: ignore[assignment]

    sample_ascii = "  [ ] guru                 Gentoo User Repository (community overlay with many ebuilds)"
    sample_cjk = "  [✓] desktop-plasma       KDE Plasma Wayland 桌面环境与中文输入法支持"
    for label, fn, txt in (
        ("pad_ascii_3600x", modals.pad, sample_ascii),
        ("clip_ascii_3600x", modals.clip, sample_ascii),
        ("pad_cjk_1000x", modals.pad, sample_cjk),
    ):
        iters = 1000 if "1000x" in label else 3600
        fn(txt, 62)
        ts = []
        for _ in range(reps):
            t0 = time.perf_counter()
            for _ in range(iters):
                fn(txt, 62)
            ts.append((time.perf_counter() - t0) * 1000.0)
        out[label] = {"median_ms": round(statistics.median(ts), 2), "min_ms": round(min(ts), 2)}
    return out


# ---------------------------------------------------------------------------
# Reporting & Before/After Comparison
# ---------------------------------------------------------------------------

def _print_report(data: dict[str, object]) -> None:
    suites: dict[str, dict] = data["suites"]  # type: ignore[assignment]
    meta: dict[str, object] = data["meta"]  # type: ignore[assignment]
    print(f"LocezOS Perf Harness · Python {meta['python']} · {meta['machine']} · runs={meta['runs']}")

    if "e2e" in suites:
        print("\n=== Suite 1: E2E CLI Subprocess Wall Times ===")
        print(f"{'Case':<28} {'Med(ms)':>8} {'P95(ms)':>8} {'Min(ms)':>8} {'Max(ms)':>8} {'RC':>3}")
        print("-" * 68)
        for k, v in suites["e2e"].items():
            print(f"{k:<28} {v['median_ms']:>8.2f} {v['p95_ms']:>8.2f} {v['min_ms']:>8.2f} {v['max_ms']:>8.2f} {v['rc']:>3}")

    if "importtime" in suites:
        print("\n=== Suite 2: Cold -X importtime ===")
        print(f"{'Case':<20} {'Wall(ms)':>9} {'ImpTot':>9}  Heavy Modules Loaded")
        print("-" * 88)
        for k, v in suites["importtime"].items():
            heavy = ", ".join(v["loaded_heavy"]) or "(none)"
            print(f"{k:<20} {v['wall_ms']:>9.2f} {v['import_total_ms']:>9.2f}  {heavy}")

    if "inproc" in suites:
        print("\n=== Suite 3: In-Process Wall / CPU / FS & Subprocess Counts ===")
        print(f"{'Operation':<28} {'Med(ms)':>8} {'CPU(ms)':>8} {'Opens':>6} {'Scans':>6} {'Forks':>5}")
        print("-" * 68)
        for k, v in suites["inproc"].items():
            print(f"{k:<28} {v['median_ms']:>8.2f} {v['cpu_ms']:>8.2f} {v['opens']:>6} {v['scandirs']:>6} {v['forks']:>5}")

    if "tui" in suites:
        print("\n=== Suite 4: Headless Mix Studio TUI ===")
        print(f"{'Benchmark':<28} {'Med(ms)':>8}  Details")
        print("-" * 60)
        for k, v in suites["tui"].items():
            extra = f"{v['per_frame_ms']:.3f} ms/frame ({v['items']} items)" if "per_frame_ms" in v else ""
            print(f"{k:<28} {v['median_ms']:>8.2f}  {extra}")


def _compare_reports(before: dict[str, object], after: dict[str, object], fail_pct: float | None) -> int:
    b_suites: dict[str, dict] = before.get("suites", {})  # type: ignore[assignment]
    a_suites: dict[str, dict] = after.get("suites", {})  # type: ignore[assignment]
    regressions: list[str] = []

    print("\n" + "=" * 92)
    print("BEFORE vs AFTER COMPARISON")
    print("=" * 92)

    for suite_name in ALL_SUITES:
        if suite_name not in b_suites or suite_name not in a_suites:
            continue
        metric_key = "wall_ms" if suite_name == "importtime" else "median_ms"
        noise_ms = 1.5 if suite_name in ("e2e", "importtime") else 0.5
        print(f"\n[{suite_name}]")
        if suite_name == "inproc":
            print(f"{'Key':<28} {'Before':>8} {'After':>8} {'Speedup':>8} {'Opens':>11} {'Forks':>7}")
            print("-" * 76)
        else:
            print(f"{'Key':<28} {'Before':>8} {'After':>8} {'Speedup':>8} {'Delta':>9}")
            print("-" * 66)

        for key, a_val in a_suites[suite_name].items():
            if key not in b_suites[suite_name]:
                continue
            b_val = b_suites[suite_name][key]
            b_ms = float(b_val[metric_key])
            a_ms = float(a_val[metric_key])
            speedup = (b_ms / a_ms) if a_ms > 0 else float("inf")
            delta_pct = ((a_ms - b_ms) / b_ms * 100.0) if b_ms > 0 else 0.0

            if suite_name == "inproc":
                op_col = f"{b_val['opens']}->{a_val['opens']}"
                fk_col = f"{b_val['forks']}->{a_val['forks']}"
                print(f"{key:<28} {b_ms:>7.2f}m {a_ms:>7.2f}m {speedup:>7.2f}x {op_col:>11} {fk_col:>7}")
            else:
                print(f"{key:<28} {b_ms:>7.2f}m {a_ms:>7.2f}m {speedup:>7.2f}x {delta_pct:>+8.1f}%")

            if fail_pct is not None and not key.startswith("python3_") and delta_pct > fail_pct and (a_ms - b_ms) > noise_ms:
                regressions.append(f"{suite_name}.{key}: {b_ms:.2f}ms -> {a_ms:.2f}ms ({delta_pct:+.1f}%)")

    if regressions:
        print(f"\nREGRESSIONS (> +{fail_pct:.1f}%):")
        for r in regressions:
            print(f"  FAIL  {r}")
        return 1
    if fail_pct is not None:
        print(f"\nPASS: zero regressions exceeding +{fail_pct:.1f}%.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="LocezOS zero-dependency performance benchmark harness")
    ap.add_argument("--runs", type=int, default=5, help="Timed iterations per case (default: 5)")
    ap.add_argument("--only", help=f"Comma-separated subset of suites ({','.join(ALL_SUITES)})")
    ap.add_argument("--save", help="Save structured JSON benchmark report to this path")
    ap.add_argument("--compare", help="Compare results against a previously saved JSON baseline")
    ap.add_argument("--fail-pct", type=float, default=None, help="Exit non-zero if any benchmark regresses above this %%")
    args = ap.parse_args(argv)

    if args.only:
        selected = [s.strip() for s in args.only.split(",") if s.strip()]
        bad = [s for s in selected if s not in ALL_SUITES]
        if bad:
            ap.error(f"unknown suite(s): {', '.join(bad)} (expected subset of {', '.join(ALL_SUITES)})")
    else:
        selected = list(ALL_SUITES)

    suites_out: dict[str, object] = {}
    with tempfile.TemporaryDirectory(prefix="locezos-bench-") as tmp:
        garden = Path(tmp) / "bench-blooms"
        host = build_bench_garden(garden)
        if "e2e" in selected:
            suites_out["e2e"] = run_e2e_suite(garden, host, args.runs)
        if "importtime" in selected:
            suites_out["importtime"] = run_importtime_suite(args.runs)
        if "inproc" in selected:
            suites_out["inproc"] = run_inproc_suite(garden, host, args.runs)
        if "tui" in selected:
            suites_out["tui"] = run_tui_suite(garden, host, args.runs)

    payload: dict[str, object] = {
        "schema_version": 1,
        "meta": {
            "python": platform.python_version(),
            "machine": platform.machine(),
            "kernel": platform.release(),
            "runs": args.runs,
            "suites": selected,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        },
        "suites": suites_out,
    }

    _print_report(payload)

    if args.save:
        dst = Path(args.save)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"\nSaved benchmark report -> {dst}")

    if args.compare:
        before = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        return _compare_reports(before, payload, args.fail_pct)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
