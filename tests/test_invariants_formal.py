"""Executable formal-verification & bounded-model-checking suite for LocezOS invariants.

Encodes all 78 formal invariants specified in `docs/INVARIANTS.md`:
  - 16 baseline-proved invariants (`TestProvedInvariants`)
  - 33 regression & counterexample invariants (`TestCounterexampleInvariants`, covering
    `CE-01`..`CE-23` and Wave-2 regressions `NEW-CE-01`..`NEW-CE-06`)
  - 10 Phase-4 Modern OS invariants (`TestModernOSInvariants`,
    `INV-M4`..`INV-M8`, `INV-M11`..`INV-M15`, covering resolved `CE-M1`, `CE-M2`, `CE-M4`, `CE-M6`
    & 30-module/12-cmd poetic CLI closure)
  - 6 Phase-5 ("Grimoire" unified single-file `host.toml`) invariants
    (`TestGrimoireInvariants`, `INV-G1`..`INV-G6`)
  - 6 Wave-7 Path-Independence & Deletion Convergence invariants
    (`TestDeletionConvergenceInvariants`, `INV-DEL1`..`INV-DEL6`)
  - 7 Wave-8 Cordis Spatiotemporal Microkernel & Multi-Provider Seam invariants
    (`TestCordisInvariants`, `INV-CRD1`..`INV-CRD7`).

Completely hermetic: runs in temporary directories with zero mutations to `/etc` or the repo.
"""

from __future__ import annotations

import argparse
import ast
from contextlib import redirect_stdout
import io
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from unittest import mock
import urllib.error

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from locezos import (
    ai,
    amber,
    cli,
    completions,
    config,
    doctor,
    draft,
    fleet,
    grimoire,
    hardware,
    init_host,
    kernel,
    layers,
    mix_ops,
    mix_tui,
    mixins,
    packages,
    pacman,
    portage,
    plugins,
    realm,
    system,
    veil,
    wish,
)
from locezos.context import Context

from helpers import make_host_ctx


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }


_VISIBLE_CLI_CMDS: tuple[str, ...] = (
    "seed", "wish", "mix", "bloom", "weave", "prune", "gather",
    "card", "status", "doctor", "veil", "garden",
)
_RETIRED_CLI_CMDS: tuple[str, ...] = (
    "awaken", "bouquet", "amber", "distill", "rewind", "init", "lint",
    "verify", "diff", "deploy", "update", "mixins", "probe", "context",
    "check", "seal", "crossdev", "rings",
)


def _iter_parser_handlers(parser: argparse.ArgumentParser, path: tuple[str, ...] = (), inherited: str | None = None):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sp in action.choices.items():
                handler = sp.get_default("handler") or inherited
                cur = (*path, name)
                yield cur, handler
                yield from _iter_parser_handlers(sp, cur, handler)


def _quiet(fn, *args, **kwargs):
    with redirect_stdout(io.StringIO()):
        return fn(*args, **kwargs)


class TestProvedInvariants(unittest.TestCase):
    """16 formally proved invariants — MUST pass on HEAD and remain green after all refactors."""

    def test_inv_l1_mixin_chain_cycle_termination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            ma = ctx.garden_root / "profiles/mixins/cyc_a"
            mb = ctx.garden_root / "profiles/mixins/cyc_b"
            ma.mkdir(parents=True)
            mb.mkdir(parents=True)
            (ma / "parent").write_text("../../mixins/cyc_b\n../../mixins/cyc_a\n", encoding="utf-8")
            (mb / "parent").write_text("../../mixins/cyc_a\n", encoding="utf-8")
            prof = ctx.garden_root / "profiles/hosts/box"
            (prof / "parent").write_text("../../mixins/cyc_a\n", encoding="utf-8")
            chain = system.resolve_mixin_chain(ctx, prof)
            self.assertEqual(set(chain), {ma.resolve(), mb.resolve()})
            self.assertEqual(len(chain), len(set(chain)))

    def test_inv_l2a_cross_layer_etc_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            fw_etc = ctx.framework_root / "hosts/common/etc/test.conf"
            mx_etc = ctx.framework_root / "profiles/mixins/base/etc/test.conf"
            gc_etc = ctx.garden_root / "hosts/common/etc/test.conf"
            h_etc = ctx.garden_root / "hosts/box/etc/test.conf"
            for p, val in ((fw_etc, "fw"), (mx_etc, "mx"), (gc_etc, "gc"), (h_etc, "host")):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(val, encoding="utf-8")

            spec = system.resolve_host(ctx, "box")
            self.assertEqual(system.collect_etc_map(spec)[Path("test.conf")], h_etc)
            h_etc.unlink()
            self.assertEqual(system.collect_etc_map(spec)[Path("test.conf")], gc_etc)
            gc_etc.unlink()
            self.assertEqual(system.collect_etc_map(spec)[Path("test.conf")], mx_etc)
            mx_etc.unlink()
            self.assertEqual(system.collect_etc_map(spec)[Path("test.conf")], fw_etc)

    def test_inv_l3_repos_conf_precedence_matches_rsync(self) -> None:
        if not shutil.which("rsync"):
            self.skipTest("rsync unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            hi, lo, dst = t / "hi", t / "lo", t / "dst"
            hi.mkdir()
            lo.mkdir()
            dst.mkdir()
            (hi / "a.conf").write_text("HIGH\n", encoding="utf-8")
            (lo / "a.conf").write_text("LOW\n", encoding="utf-8")
            (lo / "b.conf").write_text("LOW_ONLY\n", encoding="utf-8")
            subprocess.run(["rsync", "-rpci", "--delete", f"{hi}/", f"{lo}/", f"{dst}/"], check=True, capture_output=True)
            self.assertEqual((dst / "a.conf").read_text(encoding="utf-8"), "HIGH\n")
            self.assertEqual((dst / "b.conf").read_text(encoding="utf-8"), "LOW_ONLY\n")
            self.assertEqual(portage._plan_dir_sync("repos", [hi, lo], dst), [])

    def test_inv_l7_garden_root_resolution_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            fw = t / "fw"
            g_explicit = t / "g_explicit"
            g_env = t / "g_env"
            g_cfg = t / "g_cfg"
            for d in (fw, g_explicit, g_env, g_cfg):
                (d / "hosts").mkdir(parents=True)
                (d / "profiles").mkdir(parents=True)
                (d / "profiles/repo_name").write_text(f"{d.name}\n", encoding="utf-8")
            cfg_file = t / "garden.cfg"
            cfg_file.write_text(f"# comment\n{g_cfg}\n", encoding="utf-8")

            with mock.patch.dict(os.environ, {"LOCEZOS_GARDEN": str(g_env)}):
                self.assertEqual(
                    config.resolve_garden_root(g_explicit, framework_root=fw, config_paths=(cfg_file,)),
                    g_explicit.resolve(),
                )
                self.assertEqual(
                    config.resolve_garden_root(None, framework_root=fw, config_paths=(cfg_file,)),
                    g_env.resolve(),
                )
            with mock.patch.dict(os.environ, {"LOCEZOS_GARDEN": ""}):
                with mock.patch.object(Path, "cwd", return_value=fw):
                    self.assertEqual(
                        config.resolve_garden_root(None, framework_root=fw, config_paths=(cfg_file,)),
                        g_cfg.resolve(),
                    )
                    self.assertEqual(
                        config.resolve_garden_root(None, framework_root=fw, config_paths=()),
                        fw.resolve(),
                    )

    def test_inv_b2_install_does_not_clobber_symlink_target(self) -> None:
        if not shutil.which("install"):
            self.skipTest("install unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            victim = t / "victim.txt"
            victim.write_text("KEEP\n", encoding="utf-8")
            sym = t / "target.conf"
            sym.symlink_to(victim)
            src = t / "src.conf"
            src.write_text("NEW\n", encoding="utf-8")
            subprocess.run(["install", "-D", "-m", "644", str(src), str(sym)], check=True)
            self.assertFalse(sym.is_symlink())
            self.assertEqual(victim.read_text(encoding="utf-8"), "KEEP\n")
            self.assertEqual(sym.read_text(encoding="utf-8"), "NEW\n")

    def test_inv_b6_default_bloom_never_overwrites_diff_kernel_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx_base = make_host_ctx(base, "box", split=True)
            kdir = base / "usr_src_linux"
            kdir.mkdir()
            kcfg = kdir / ".config"
            kcfg.write_text("CONFIG_LIVE=y\n", encoding="utf-8")
            repo_kcfg = ctx_base.garden_root / "hosts/box/kernel/config"
            repo_kcfg.parent.mkdir(parents=True, exist_ok=True)
            repo_kcfg.write_text("CONFIG_REPO=y\n", encoding="utf-8")
            ctx = Context(ctx_base.framework_root, ctx_base.garden_root, kernel_link=kdir, kernel_dotconfig=kcfg)
            spec = system.resolve_host(ctx, "box")
            changed = _quiet(layers.LAYER_MAP["kernel"].reconcile, ctx, spec, dry_run=False, explicit=False)
            self.assertFalse(changed)
            self.assertEqual(kcfg.read_text(encoding="utf-8"), "CONFIG_LIVE=y\n")

    def test_inv_d1_host_draft_discard_purity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            spec = system.resolve_host(ctx, "box")
            before_fw = _snapshot_tree(ctx.framework_root)
            before_gd = _snapshot_tree(ctx.garden_root)
            d = draft.HostDraft.load(ctx, spec)
            d.toggle_mixin("hardening")
            d.toggle_mixin("tools")
            d.toggle_mixin_package("gaming", "gui-wm/gamescope")
            d.add_host_package("app-misc/foo")
            d.set_use_flags("media-video/mpv", "vaapi -dvd")
            d.toggle_service("sshd.service")
            d.disable_service("bluetooth.service")
            d.set_ssh_port("2222")
            d.set_open_ports("tcp", "80, 443")
            d.toggle_forward_policy()
            d.add_overlay("guru", "git", "https://example.invalid/guru.git")
            _ = d.diff_lines()
            self.assertEqual(_snapshot_tree(ctx.framework_root), before_fw)
            self.assertEqual(_snapshot_tree(ctx.garden_root), before_gd)

    def test_inv_d3a_toggle_mixin_involution_and_use_3cycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            spec = system.resolve_host(ctx, "box")
            d = draft.HostDraft.load(ctx, spec)
            orig = list(d.mixins)
            for m in ("base", "tools", "hardening", "containers"):
                d.toggle_mixin(m)
                d.toggle_mixin(m)
                self.assertEqual(d.mixins, orig)
                self.assertEqual(d.diff_lines(), [])

        cycle = mix_tui.cycle_use_override
        for default_on in (True, False):
            s0 = None
            s1 = cycle(s0, default_on)
            s2 = cycle(s1, default_on)
            s3 = cycle(s2, default_on)
            self.assertEqual(len({s0, s1, s2}), 3)
            self.assertIsNone(s3)

    def test_inv_p1_checked_in_upstream_repo_passes_strict_lint(self) -> None:
        real_ctx = Context(config.REPO_ROOT, config.REPO_ROOT)
        self.assertEqual(mixins.lint_repo(real_ctx, config.REPO_ROOT, is_upstream=True), [])

    def test_inv_t1_template_rendering_determinism(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            (ctx.garden_root / "profiles/hosts/box/parent").write_text(
                "gentoo:default/linux/amd64/23.0/systemd\nlocezos:mixins/hardening\nlocezos:mixins/tsshd\n",
                encoding="utf-8",
            )
            (ctx.garden_root / "hosts/box/host.toml").write_text(
                '[network]\nssh_port = 2222\nopen_tcp_ports = [80, 443]\n',
                encoding="utf-8",
            )
            spec = system.resolve_host(ctx, "box")
            src = ctx.framework_root / "profiles/mixins/hardening/etc/nftables.conf.tmpl"
            out1 = system.read_etc_content(ctx, spec, src)
            out2 = system.read_etc_content(ctx, spec, src)
            self.assertEqual(out1, out2)

    def test_inv_s1_public_repo_privacy_clean(self) -> None:
        patterns = {
            "private_ip": re.compile(r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"),
            "mac": re.compile(r"\b(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}\b"),
            "uuid": re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
            "privkey": re.compile(r"BEGIN (?:RSA|OPENSSH|EC|DSA|PGP) PRIVATE KEY"),
            "token": re.compile(r"(?:ghp_|github_pat_|sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})"),
        }
        hits: list[str] = []
        for sub in ("hosts", "profiles", "src", "skills"):
            base = config.REPO_ROOT / sub
            if not base.exists():
                continue
            for p in sorted(base.rglob("*")):
                if not p.is_file() or "__pycache__" in p.parts or p.suffix in (".pyc", ".png", ".jpg", ".webp"):
                    continue
                txt = p.read_text(encoding="utf-8", errors="replace")
                for kind, rx in patterns.items():
                    if rx.search(txt):
                        hits.append(f"{kind}:{p.relative_to(config.REPO_ROOT)}")
        self.assertEqual(hits, [])

    def test_inv_s2_plugin_path_traversal_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            pdir = ctx.garden_root / "plugins"
            pdir.mkdir(parents=True, exist_ok=True)
            hidden = pdir / ".secret"
            hidden.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            hidden.chmod(0o755)
            outside = ctx.garden_root / "outside_exec"
            outside.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            outside.chmod(0o755)
            for bad in ("", ".", "..", "../outside_exec", "a/b", "-flag", ".secret"):
                self.assertIsNone(plugins.find_plugin(ctx, bad), f"plugin name {bad!r} should be rejected")

    def test_inv_h1_portable_init_offline_determinism(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx1 = make_host_ctx(Path(tmp) / "a", "existing", split=True)
            ctx2 = make_host_ctx(Path(tmp) / "b", "existing", split=True)
            p = cli.build_parser()
            ns_uni = cli.parse_cli_args(p, ["seed", "host", "newhost", "--portable", "--preset", "minimal"])
            ns_cls = cli.parse_cli_args(p, ["seed", "host", "classicbox", "--portable", "--preset", "minimal", "--classic"])
            with mock.patch.object(hardware, "probe_hardware", side_effect=AssertionError("must not probe")):
                _quiet(cli.resolve_handler(ns_uni.handler), ctx1, ns_uni)
                _quiet(cli.resolve_handler(ns_uni.handler), ctx2, ns_uni)
                _quiet(cli.resolve_handler(ns_cls.handler), ctx1, ns_cls)
                _quiet(cli.resolve_handler(ns_cls.handler), ctx2, ns_cls)
            uni1 = (ctx1.garden_root / "hosts/newhost/host.toml").read_text(encoding="utf-8")
            self.assertEqual(uni1, (ctx2.garden_root / "hosts/newhost/host.toml").read_text(encoding="utf-8"))
            self.assertEqual(tomllib.loads(uni1)["hardware"]["make_jobs"], 2)
            self.assertEqual(tomllib.loads(uni1)["portage"]["emerge_jobs"], 2)
            cls1 = (ctx1.garden_root / "hosts/classicbox/make.conf").read_text(encoding="utf-8")
            self.assertEqual(cls1, (ctx2.garden_root / "hosts/classicbox/make.conf").read_text(encoding="utf-8"))
            self.assertIn('MAKEOPTS="-j2 -l2"', cls1)

    def _scan_pkg_ast(self) -> tuple[dict[str, set[str]], list[str], list[str], list[str]]:
        pkg = config.PACKAGE_ROOT
        graph: dict[str, set[str]] = {}
        func_local: list[str] = []
        priv_from: list[str] = []
        priv_attr: list[str] = []

        for py in sorted(pkg.glob("*.py")):
            mod = py.stem
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            deps: set[str] = set()
            aliases: set[str] = set()
            for node in tree.body:
                if isinstance(node, ast.ImportFrom) and node.level == 1:
                    if node.module:
                        deps.add(node.module)
                        for a in node.names:
                            if a.name.startswith("_"):
                                priv_from.append(f"{mod}:{node.lineno} from .{node.module} import {a.name}")
                    else:
                        for a in node.names:
                            deps.add(a.name)
                            aliases.add(a.asname or a.name)
                elif isinstance(node, ast.If):
                    for inner in ast.walk(node):
                        if isinstance(inner, ast.ImportFrom) and inner.level == 1:
                            if inner.module:
                                deps.add(inner.module)
                            else:
                                for a in inner.names:
                                    deps.add(a.name)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for inner in ast.walk(node):
                        if isinstance(inner, ast.ImportFrom) and inner.level == 1:
                            func_local.append(f"{mod}.{node.name}:{inner.lineno}")
                elif (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id in aliases
                    and node.attr.startswith("_")
                ):
                    priv_attr.append(f"{mod}:{node.lineno} -> {node.value.id}.{node.attr}")
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "import_module"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                    and node.args[0].value.startswith(".")
                ):
                    deps.add(node.args[0].value.lstrip("."))
            graph[mod] = deps

        p = cli.build_parser()
        for _, h in _iter_parser_handlers(p):
            if h and ":" in h:
                m = h.split(":", 1)[0]
                if m != "cli" and m in graph:
                    graph.setdefault("cli", set()).add(m)
        return graph, func_local, priv_from, priv_attr

    def test_inv_c1_full_import_dag_acyclic(self) -> None:
        graph, _, _, _ = self._scan_pkg_ast()
        self.assertEqual(len(graph), 30, f"Expected 30 modules, got {len(graph)}: {sorted(graph)}")
        self.assertIn("kernel", graph)
        self.assertIn("pacman", graph)
        self.assertNotIn("chrono", graph)
        l3_plus = {"portage", "pacman", "layers", "realm", "veil", "mixins"}
        self.assertTrue(
            graph["kernel"].isdisjoint(l3_plus),
            f"L2.5 kernel.py must never import L3+ modules: {sorted(graph['kernel'] & l3_plus)}",
        )
        self.assertTrue(
            graph["kernel"] <= {"config", "context", "system", "ui"},
            f"L2.5 kernel.py may only import L0-L2 modules, got: {sorted(graph['kernel'])}",
        )
        self.assertTrue(
            graph["pacman"] <= {"config", "context", "grimoire", "kernel", "system", "ui"},
            f"L3 pacman.py must stay strictly isolated from portage/layers/mixins, got: {sorted(graph['pacman'])}",
        )
        self.assertNotIn("realm", graph.get("system", set()), "L2 system.py must never import L3 realm.py")
        self.assertNotIn("kernel", graph.get("system", set()), "L2 system.py must never import L2.5 kernel.py")
        state: dict[str, int] = {}

        def _dfs(u: str, path: list[str]) -> None:
            state[u] = 1
            for v in sorted(graph.get(u, ())):
                if v not in graph:
                    continue
                if state.get(v) == 1:
                    self.fail(f"Import cycle: {' -> '.join([*path, v])}")
                if state.get(v, 0) == 0:
                    _dfs(v, [*path, v])
            state[u] = 2

        for m in sorted(graph):
            if state.get(m, 0) == 0:
                _dfs(m, [m])

    def test_inv_c2_strict_module_encapsulation(self) -> None:
        _, func_local, priv_from, priv_attr = self._scan_pkg_ast()
        self.assertEqual(func_local, [])
        self.assertEqual(priv_from, [])
        self.assertEqual(priv_attr, [])

    def test_inv_c3_all_cli_handlers_and_fish_completion_sync(self) -> None:
        p = cli.build_parser()
        sub = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction))
        visible = tuple(k for k, v in completions.CLI_SCHEMA["subs"].items() if not v.get("hidden"))
        hidden = {k for k, v in completions.CLI_SCHEMA["subs"].items() if v.get("hidden")}
        self.assertEqual(visible, _VISIBLE_CLI_CMDS)
        self.assertEqual(len(visible), 12)
        self.assertEqual(hidden, {"completions"})
        self.assertEqual(set(sub.choices), set(_VISIBLE_CLI_CMDS) | {"completions"})
        help_txt = p.format_help()
        self.assertNotIn("completions", help_txt)
        for cmd in _VISIBLE_CLI_CMDS:
            self.assertIn(cmd, help_txt)
        top_cands = [v for v, _ in completions.compute_completions([], "")]
        self.assertEqual(top_cands, list(_VISIBLE_CLI_CMDS))
        for path, h in _iter_parser_handlers(p):
            self.assertIsNotNone(h, f"{' '.join(path)} missing handler")
            self.assertTrue(callable(cli.resolve_handler(h)), f"{' '.join(path)} -> {h} not callable")
        for retired in _RETIRED_CLI_CMDS:
            self.assertNotIn(retired, sub.choices, f"retired top-level command still registered: {retired}")
            self.assertNotIn(retired, top_cands, f"retired top-level command in completions: {retired}")
            with mock.patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    cli.main([retired])
            self.assertEqual(cm.exception.code, 2, f"retired top-level command {retired!r} must exit 2")
        with mock.patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit) as cm_lock:
                cli.main(["garden", "lock"])
        self.assertEqual(cm_lock.exception.code, 2, "retired 'garden lock' subcommand must exit 2")
        checked_in = (config.REPO_ROOT / "hosts/common/etc/fish/completions/locezos.fish").read_text(encoding="utf-8")
        self.assertEqual(checked_in, completions.render_completions("fish", "locezos"))


class TestCounterexampleInvariants(unittest.TestCase):
    """33 executable invariant assertions covering CE-01..CE-23 and NEW-CE-01..NEW-CE-06."""

    def test_inv_d2a_ce01_activate_mixin_and_drop_redundant_host_pkg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            (ctx.garden_root / "profiles/hosts/box/parent").write_text(
                "gentoo:default/linux/amd64/23.0/systemd\nlocezos:mixins/base\n", encoding="utf-8"
            )
            (ctx.garden_root / "profiles/hosts/box/packages").write_text("app-misc/mc\n", encoding="utf-8")
            spec = system.resolve_host(ctx, "box")
            d = draft.HostDraft.load(ctx, spec)
            d.toggle_mixin("tools")  # tools provides app-misc/mc
            d.remove_or_restore_host_override("app-misc/mc", is_excluded=False)
            _quiet(d.commit, ctx, spec)
            reloaded = draft.HostDraft.load(ctx, system.resolve_host(ctx, "box"))
            self.assertEqual(reloaded.excluded, set())
            self.assertEqual(reloaded.added, set())

    def test_inv_d2b_ce02_remove_mixin_and_clear_stale_exclusion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            (ctx.garden_root / "profiles/hosts/box/packages").write_text("-app-misc/mc\n", encoding="utf-8")
            spec = system.resolve_host(ctx, "box")
            d = draft.HostDraft.load(ctx, spec)
            d.toggle_mixin("tools")
            d.remove_or_restore_host_override("app-misc/mc", is_excluded=True)
            _quiet(d.commit, ctx, spec)
            reloaded = draft.HostDraft.load(ctx, system.resolve_host(ctx, "box"))
            self.assertEqual(reloaded.added, set())
            self.assertEqual(reloaded.excluded, set())

    def test_inv_t3_ce03_explicit_forward_drop_survives_containers_and_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            (ctx.garden_root / "profiles/hosts/box/parent").write_text(
                "gentoo:default/linux/amd64/23.0/systemd\nlocezos:mixins/hardening\nlocezos:mixins/containers\n",
                encoding="utf-8",
            )
            (ctx.garden_root / "hosts/box/host.toml").write_text('[network]\nforward_policy = "drop"\n', encoding="utf-8")
            spec = system.resolve_host(ctx, "box")
            self.assertEqual(system.build_etc_template_vars(ctx, spec)["fwd_policy"], "drop")
            d = draft.HostDraft.load(ctx, spec)
            self.assertEqual(d.effective_network_summary()["forward_policy"], "drop")
            d.set_ssh_port("2222")
            _quiet(d.commit, ctx, spec)
            after = system.build_etc_template_vars(ctx, system.resolve_host(ctx, "box"))
            self.assertEqual(after["fwd_policy"], "drop")

    def test_inv_d5_ce04_mixin_toggle_marks_services_changed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            spec = system.resolve_host(ctx, "box")
            d = draft.HostDraft.load(ctx, spec)
            d.toggle_mixin("hardening")
            res = _quiet(d.commit, ctx, spec)
            self.assertTrue(res["changed_services"])

    def test_inv_d2c_ce05_draft_overlay_pkg_on_excluded_and_inherited(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            (ctx.garden_root / "profiles/hosts/box/packages").write_text("-app-misc/mc\n", encoding="utf-8")
            spec = system.resolve_host(ctx, "box")
            d = draft.HostDraft.load(ctx, spec)
            d.add_host_package("app-misc/mc::guru")
            _quiet(d.commit, ctx, spec)
            ov_kw = ctx.garden_root / "hosts/box/package.accept_keywords/00-overlays"
            self.assertTrue(ov_kw.is_file(), "Restoring excluded pkg with ::overlay must write 00-overlays keyword")
            self.assertIn("app-misc/mc::guru", ov_kw.read_text(encoding="utf-8"))

            d2 = draft.HostDraft.load(ctx, system.resolve_host(ctx, "box"))
            d2.add_host_package("app-misc/mc::guru")
            _quiet(d2.commit, ctx, system.resolve_host(ctx, "box"))
            reloaded = draft.HostDraft.load(ctx, system.resolve_host(ctx, "box"))
            self.assertEqual(d2.added, reloaded.added)

    def test_inv_d2d_ce06_draft_overlay_uri_update_detected_and_committed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            rc = ctx.garden_root / "hosts/box/repos.conf"
            rc.mkdir(parents=True, exist_ok=True)
            (rc / "guru.conf").write_text(
                "[guru]\nlocation = /var/db/repos/guru\nsync-type = git\nsync-uri = https://old.invalid/guru.git\n",
                encoding="utf-8",
            )
            spec = system.resolve_host(ctx, "box")
            d = draft.HostDraft.load(ctx, spec)
            d.add_overlay("guru", "git", "https://new.invalid/guru.git")
            self.assertTrue(d.diff_lines(), "Updating overlay URI must appear in diff_lines()")
            _quiet(d.commit, ctx, spec)
            self.assertIn("https://new.invalid/guru.git", (rc / "guru.conf").read_text(encoding="utf-8"))

    def test_inv_d3b_ce07_toggle_mixin_package_and_service_involution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            (ctx.garden_root / "profiles/hosts/box/packages").write_text("-gui-wm/gamescope\n", encoding="utf-8")
            spec = system.resolve_host(ctx, "box")
            d = draft.HostDraft.load(ctx, spec)
            before = (set(d.added), set(d.excluded))
            d.toggle_mixin_package("gaming", "gui-wm/gamescope")
            d.toggle_mixin_package("gaming", "gui-wm/gamescope")
            self.assertEqual((set(d.added), set(d.excluded)), before)
            self.assertEqual(d.diff_lines(), [])

            d.disable_service("custom.service")
            before_svc = dict(d.services)
            d.toggle_service("custom.service")
            d.toggle_service("custom.service")
            self.assertEqual(d.services, before_svc)

    def test_inv_l5_ce08_draft_matches_transitive_parents_and_cross_mixin_exclusions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            gstack = ctx.garden_root / "profiles/mixins/stack"
            gstack.mkdir(parents=True)
            (gstack / "parent").write_text("locezos:mixins/tsshd\nlocezos:mixins/containers\n", encoding="utf-8")
            gnomc = ctx.garden_root / "profiles/mixins/no-mc"
            gnomc.mkdir(parents=True)
            (gnomc / "packages").write_text("-app-misc/mc\n", encoding="utf-8")
            (ctx.garden_root / "profiles/hosts/box/parent").write_text(
                "gentoo:default/linux/amd64/23.0/systemd\nlocezos:mixins/tools\n../../mixins/no-mc\n../../mixins/stack\n",
                encoding="utf-8",
            )
            spec = system.resolve_host(ctx, "box")
            d = draft.HostDraft.load(ctx, spec)
            net_sum = d.effective_network_summary()
            self.assertIn("61001-61999", net_sum["udp_ports"])
            self.assertEqual(net_sum["forward_policy"], "accept")
            self.assertNotIn("app-misc/mc", d.active_inherited_pkgs())

    def test_inv_l4_ce09_resolve_mixin_chain_sibling_and_diamond_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            ma = ctx.garden_root / "profiles/mixins/ma"
            mb = ctx.garden_root / "profiles/mixins/mb"
            ma.mkdir(parents=True)
            mb.mkdir(parents=True)
            (mb / "parent").write_text("../ma\n", encoding="utf-8")
            prof = ctx.garden_root / "profiles/hosts/box"
            (prof / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\n../../mixins/mb\n", encoding="utf-8")
            self.assertEqual([p.name for p in system.resolve_mixin_chain(ctx, prof)], ["ma", "mb"])

            # Diamond [mb, ma] with mb -> ma: Portage evaluates ma last (highest priority)
            (mb / "parent").write_text("../../mixins/ma\n", encoding="utf-8")
            (prof / "parent").write_text(
                "gentoo:default/linux/amd64/23.0/systemd\n../../mixins/mb\n../../mixins/ma\n", encoding="utf-8"
            )
            self.assertEqual([p.name for p in system.resolve_mixin_chain(ctx, prof)][-1], "ma")

    def test_inv_s3_ce10_path_traversal_and_regex_newline_bypasses_blocked(self) -> None:
        # Regexes must reject trailing newline (\Z, not $)
        self.assertIsNone(config.HOST_NAME_RE.match("evil\n"))
        self.assertIsNone(config.REPO_NAME_RE.match("evil\n"))
        self.assertIsNone(config.ATOM_RE.match("app-misc/foo\n"))

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "box", split=True)

            # 1. resolve_host must reject ".", "..", "common"
            for bad_host in (".", "..", "common", "../box"):
                with self.assertRaises(SystemExit, msg=f"resolve_host({bad_host!r}) must reject"):
                    system.resolve_host(ctx, bad_host)

            # 2. rm_overlay must reject "../make"
            (ctx.garden_root / "hosts/box/repos.conf").mkdir(parents=True, exist_ok=True)
            mc = ctx.garden_root / "hosts/box/make.conf"
            mc.write_text('CFLAGS="-O2"\n', encoding="utf-8")
            with self.assertRaises(SystemExit):
                _quiet(mix_ops.rm_overlay, ctx, system.resolve_host(ctx, "box"), "../make")
            self.assertTrue(mc.is_file(), "rm_overlay traversal must never delete make.conf")

            # 3. completions --write must reject traversal --name
            esc = os.path.relpath(base / "pwn", ctx.framework_root / "hosts/common/etc/fish/completions")
            with self.assertRaises(SystemExit):
                _quiet(completions.cmd_completions, ctx, type("A", (), {"shell": "fish", "name": esc, "write": True})())
            self.assertFalse((base / "pwn.fish").exists())

            # 4. resolve_mixin_chain must stay inside profiles/mixins/
            prof = ctx.garden_root / "profiles/hosts/box"
            (prof / "parent").write_text("locezos:mixins/../../hosts/common\n", encoding="utf-8")
            self.assertEqual(system.resolve_mixin_chain(ctx, prof), ())

            # 5. garden_repo_dst must not escape /var/db/repos via profiles/repo_name
            (ctx.garden_root / "profiles/repo_name").write_text("../../../tmp/evil-repo\n", encoding="utf-8")
            try:
                dst = ctx.garden_repo_dst.resolve()
            except (SystemExit, ValueError):
                dst = Path("/var/db/repos/safe")
            self.assertTrue(dst.is_relative_to(Path("/var/db/repos")))

    def test_inv_s4_ce11_shell_and_ssh_option_injection_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. fleet.py SSH command must not execute injected alias or omit '--' before target
            marker_f = base / "fleet_pwn"
            fh = fleet.FleetHost(name="web", ssh="-oProxyCommand=id", port=22, alias=f"true; touch {marker_f}; #", local=False)
            captured_cmds: list[list[str]] = []

            def _fake_run(cmd, **kwargs):
                captured_cmds.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true}', stderr="")

            with mock.patch.object(system, "run", side_effect=_fake_run):
                try:
                    fleet._ssh_json_probe(fh, "card --json")
                except (SystemExit, ValueError):
                    pass
            for cmd in captured_cmds:
                # If not rejected up front, remote command must NOT execute injected touch
                if cmd and cmd[0] == "ssh":
                    self.assertIn("--", cmd, "ssh invocation must include '--' before target")
                    subprocess.run(["sh", "-c", cmd[-1]], check=False, capture_output=True)
                    self.assertFalse(marker_f.exists(), "fleet.py remote_cmd allowed shell injection!")

            # 2. weave_tmux.sh must not double-expand $ALIAS or $HOST_NAME via unquoted heredoc
            marker_t = base / "tmux_pwn"
            fake_bin = base / "bin"
            fake_bin.mkdir()
            fake_tmux = fake_bin / "tmux"
            # Mock tmux: has-session fails (not running), new-session executes the generated runner script
            fake_tmux.write_text(
                "#!/bin/sh\n"
                'case "$1" in\n'
                "  has-session) exit 1 ;;\n"
                '  new-session) shift; while [ "$1" != "-s" ]; do shift; done; shift; shift; exec "$1" ;;\n'
                "  *) exit 0 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            fake_tmux.chmod(0o755)
            script = config.SCRIPTS_DIR / "weave_tmux.sh"
            env = {**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}", "TMPDIR": str(base)}
            subprocess.run(
                ["sh", str(script), "start", f'true"; touch {marker_t}; #', "mybox", ""],
                env=env,
                check=False,
                capture_output=True,
            )
            self.assertFalse(marker_t.exists(), "weave_tmux.sh allowed shell injection via unquoted heredoc!")

            # 3. completions.render_completions must reject or safely quote metacharacter cmd_name
            for sh_name in ("fish", "zsh", "bash"):
                try:
                    out = completions.render_completions(sh_name, "locezos; touch /tmp/pwn")
                except (SystemExit, ValueError):
                    continue
                self.assertNotIn("locezos; touch /tmp/pwn", out)

    def test_inv_t2_ce12_port_validation_and_template_safety(self) -> None:
        # Unicode superscript '²' must return False (not crash); Arabic digits '٤٤٣' must return False
        self.assertFalse(config.validate_port_spec("²"))
        self.assertFalse(config.validate_port_spec("²-³"))
        self.assertFalse(config.validate_port_spec("٤٤٣"))

        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            spec = system.resolve_host(ctx, "box")
            d = draft.HostDraft.load(ctx, spec)
            ok, _ = d.set_ssh_port("²")
            self.assertFalse(ok)

            # Runtime validation against nftables injection in host.toml
            (ctx.garden_root / "profiles/hosts/box/parent").write_text("locezos:mixins/hardening\n", encoding="utf-8")
            (ctx.garden_root / "hosts/box/host.toml").write_text(
                '[network]\nforward_policy = "accept; } #"\n', encoding="utf-8"
            )
            spec_bad = system.resolve_host(ctx, "box")
            nft_src = ctx.framework_root / "profiles/mixins/hardening/etc/nftables.conf.tmpl"
            try:
                rendered = system.read_etc_content(ctx, spec_bad, nft_src).decode("utf-8")
            except (SystemExit, ValueError):
                rendered = ""
            self.assertNotIn("policy accept; } #", rendered)

            # Custom .tmpl containing literal $PATH must not raise raw KeyError
            (ctx.garden_root / "hosts/box/host.toml").unlink()
            spec_ok = system.resolve_host(ctx, "box")
            custom_tmpl = ctx.garden_root / "hosts/box/etc/profile.d/99-test.sh.tmpl"
            custom_tmpl.parent.mkdir(parents=True, exist_ok=True)
            custom_tmpl.write_text('export PATH="$PATH:/opt/bin"\n', encoding="utf-8")
            try:
                out = system.read_etc_content(ctx, spec_ok, custom_tmpl)
                self.assertIn(b"$PATH", out)
            except SystemExit:
                pass  # clean ui.die exit is also acceptable, raw KeyError is not

    def test_inv_l2b_ce13_same_layer_static_overrides_template(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            etc_d = ctx.garden_root / "hosts/box/etc"
            etc_d.mkdir(parents=True, exist_ok=True)
            (etc_d / "foo.conf").write_text("STATIC\n", encoding="utf-8")
            (etc_d / "foo.conf.tmpl").write_text("TEMPLATE\n", encoding="utf-8")
            emap = system.collect_etc_map(system.resolve_host(ctx, "box"))
            self.assertEqual(emap[Path("foo.conf")].name, "foo.conf")

    def test_inv_b3_ce14a_desired_mode_preserves_restricted_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            sudoers = t / "wheel"
            sudoers.write_text("%wheel ALL=(ALL) ALL\n", encoding="utf-8")
            sudoers.chmod(0o440)
            secret = t / "wg0.conf"
            secret.write_text("[Interface]\n", encoding="utf-8")
            secret.chmod(0o600)
            script = t / "run.sh"
            script.write_text("#!/bin/sh\n", encoding="utf-8")
            script.chmod(0o755)
            self.assertEqual(system.desired_mode(sudoers), 0o440)
            self.assertEqual(system.desired_mode(secret), 0o600)
            self.assertEqual(system.desired_mode(script), 0o755)

    def test_inv_b1_ce14b_etc_manifest_traversal_cannot_prune_outside_etc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx_base = make_host_ctx(base, "box", split=True)
            etc_root = base / "etc"
            etc_root.mkdir()
            victim = base / "outside_victim.txt"
            victim.write_text("DO_NOT_DELETE\n", encoding="utf-8")
            manifest = base / "managed-etc.json"
            h = layers._sha256_bytes(b"DO_NOT_DELETE\n")
            layers.save_etc_manifest(manifest, {"../outside_victim.txt": h, str(victim): h}, sudo=False)
            ctx = Context(ctx_base.framework_root, ctx_base.garden_root, etc_manifest_path=manifest)
            diffs = layers.plan_etc(ctx, system.resolve_host(ctx, "box"), etc_root=etc_root)
            for ch in diffs:
                if ch.action == "PRUNE":
                    self.assertTrue(
                        ch.dst.resolve().is_relative_to(etc_root.resolve()),
                        f"PRUNE escaped etc_root: {ch.dst}",
                    )

    def test_inv_b4_ce14c_plan_etc_rejects_existing_directory_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "box", split=True)
            etc_root = base / "etc"
            (etc_root / "foo.conf").mkdir(parents=True)
            src = ctx.garden_root / "hosts/box/etc/foo.conf"
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_text("data\n", encoding="utf-8")
            try:
                diffs = layers.plan_etc(ctx, system.resolve_host(ctx, "box"), etc_root=etc_root)
            except (SystemExit, ValueError, IsADirectoryError):
                return
            self.assertFalse(
                any(ch.action in ("NEW", "UPDATE") and ch.dst.is_dir() for ch in diffs),
                "plan_etc must not emit NEW/UPDATE onto an existing directory path",
            )

    def test_inv_b5_ce15_bloom_portage_idempotent_with_symlinks(self) -> None:
        if not shutil.which("rsync"):
            self.skipTest("rsync unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx_base = make_host_ctx(base, "box", split=True)
            (ctx_base.framework_root / "metadata").mkdir(parents=True, exist_ok=True)
            (ctx_base.framework_root / "metadata/layout.conf").write_text("masters = gentoo\n", encoding="utf-8")
            (ctx_base.garden_root / "metadata").mkdir(parents=True, exist_ok=True)
            (ctx_base.garden_root / "metadata/layout.conf").write_text("masters = gentoo locezos\n", encoding="utf-8")
            pu_src = ctx_base.garden_root / "hosts/box/package.use"
            pu_src.mkdir(parents=True, exist_ok=True)
            real_f = base / "shared.use"
            real_f.write_text("app-misc/foo bar\n", encoding="utf-8")
            (pu_src / "10-link").symlink_to(real_f)

            portage_dst = base / "etc_portage"
            portage_dst.mkdir()
            (portage_dst / "repos.conf").mkdir()
            repo_dst = base / "repos/locezos"
            garden_dst = base / "repos/my-blooms"
            ctx = Context(ctx_base.framework_root, ctx_base.garden_root, portage_dst=portage_dst, repo_dst=repo_dst)
            spec = system.resolve_host(ctx, "box")

            # Run apply_portage locally (strip sudo & --chown=root:root)
            orig_run = system.run

            def _local_run(cmd, *, sudo=False, check=True, capture=False, stdin_text=None):
                clean = [c for c in cmd if not c.startswith("--chown=")]
                return orig_run(clean, sudo=False, check=check, capture=True, stdin_text=stdin_text)

            with (
                mock.patch.object(Context, "garden_repo_dst", new_callable=mock.PropertyMock, return_value=garden_dst),
                mock.patch.object(system, "run", side_effect=_local_run),
            ):
                _quiet(portage.apply_portage, ctx, spec, dry_run=False)
                self.assertEqual(portage.plan_portage(ctx, spec), [])

    def test_inv_p2_ce16_abc_lint_catches_dirs_unclosed_quotes_and_bad_types(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            pudir = ctx.garden_root / "profiles/hosts/box/package.use"
            pudir.mkdir()
            (pudir / "00-bad").write_text("*/* foo\napp-misc/a VIDEO_CARDS: amdgpu\n*/bar baz\n", encoding="utf-8")
            (ctx.garden_root / "profiles/hosts/box/make.defaults").write_text('USE="unclosed\n', encoding="utf-8")
            (ctx.garden_root / "profiles/mixins/badm").mkdir(parents=True)
            (ctx.garden_root / "profiles/mixins.toml").write_text(
                '[badm]\noverlays = "locez"\nservices = "sshd.service"\n', encoding="utf-8"
            )
            issues = mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False)
            joined = "\n".join(f"{sev}:{loc}:{msg}" for sev, loc, msg in issues)
            self.assertIn("package.use", joined)
            self.assertIn("make.defaults", joined)
            self.assertIn("mixins.toml", joined)

    def test_inv_p3_ce16_def_profile_serialization_preserves_comments_and_dedups_use(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            pf = ctx.garden_root / "profiles/hosts/box/packages"
            pf.write_text("# Header\napp-misc/a\n# Section comment\napp-misc/z\n", encoding="utf-8")
            h, atoms = mix_ops.read_packages_file(pf)
            mix_ops.write_packages_file(pf, h, atoms, "box")
            self.assertIn("# Section comment", pf.read_text(encoding="utf-8"))

            pu = ctx.garden_root / "profiles/hosts/box/package.use"
            pu.write_text("media-video/mpv vaapi\nmedia-video/mpv -dvd\n", encoding="utf-8")
            spec = system.resolve_host(ctx, "box")
            d = draft.HostDraft.load(ctx, spec)
            self.assertEqual(set(d.orig_use.get("media-video/mpv", [])), {"vaapi", "-dvd"})
            _quiet(mix_ops.set_use_flags, ctx, spec, "media-video/mpv", ["vulkan"])
            mpv_lines = [l for l in pu.read_text(encoding="utf-8").splitlines() if l.startswith("media-video/mpv ")]
            self.assertEqual(len(mpv_lines), 1)

    def test_inv_h3_ce17c_recommend_portage_jobs_bounds(self) -> None:
        for threads in (1, 2, 4, 8, 32):
            for ram in (0.0, 1.0, 2.0, 4.0, 8.0, 32.0):
                mj, ej = hardware.recommend_portage_jobs(threads, ram)
                self.assertGreaterEqual(mj, 1)
                self.assertGreaterEqual(ej, 1)
                self.assertLessEqual(mj, threads)
                self.assertLessEqual(ej, mj, f"emerge_jobs={ej} > make_jobs={mj} for threads={threads}, ram={ram}")

    def test_inv_h4_ce17_abd_init_profiles_desc_and_ssh_port_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "web-01", arch="amd64", split=True)
            p = cli.build_parser()
            # 1. Invalid --ssh-port must be rejected (both default unified and --classic)
            for extra in ((), ("--classic",)):
                ns_bad = cli.parse_cli_args(p, ["seed", "host", "badssh", "--portable", "--preset", "minimal", "--ssh-port", "99999", *extra])
                with self.assertRaises(SystemExit):
                    _quiet(cli.resolve_handler(ns_bad.handler), ctx, ns_bad)

            # 2. Prefix collision: hosts/web must still be added when hosts/web-01 exists
            ns_web = cli.parse_cli_args(p, ["seed", "host", "web", "--portable", "--preset", "minimal", "--classic"])
            _quiet(cli.resolve_handler(ns_web.handler), ctx, ns_web)
            desc_entries = [l.split()[1] for l in (ctx.garden_root / "profiles/profiles.desc").read_text(encoding="utf-8").splitlines() if len(l.split()) >= 2 and not l.startswith("#")]
            self.assertIn("hosts/web", desc_entries)

            # 3. --force --arch arm64 must update profiles.desc arch
            ns_arm = cli.parse_cli_args(p, ["seed", "host", "web-01", "--portable", "--arch", "arm64", "--preset", "minimal", "--classic", "--force"])
            _quiet(cli.resolve_handler(ns_arm.handler), ctx, ns_arm)
            self.assertEqual(mix_ops.detect_host_arch(ctx, system.resolve_host(ctx, "web-01")), "arm64")

    def test_inv_h5_ce18_doctor_strict_text_matches_json_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            warn_only = [doctor.DoctorCheck("git:my-blooms", "warn", "git status failed", fix=None)]
            with mock.patch.object(doctor, "run_doctor_checks", return_value=warn_only):
                with self.assertRaises(SystemExit):
                    _quiet(doctor.cmd_doctor, ctx, type("A", (), {"host": "box", "json": True, "strict": True})())
                with self.assertRaises(SystemExit, msg="text doctor --strict must exit non-zero on warn even when fix=None"):
                    _quiet(doctor.cmd_doctor, ctx, type("A", (), {"host": "box", "json": False, "strict": True})())

    def test_inv_c4_ce19_cli_parsing_completions_and_plugin_dispatch(self) -> None:
        p = cli.build_parser()
        # 1. Adjacent 'mix use' tokens in other subcommands must not trigger mix-use rewrite
        ns_add = cli.parse_cli_args(p, ["mix", "add", "mix", "use", "--with-overlays"])
        self.assertTrue(ns_add.with_overlays)
        self.assertNotIn("--with-overlays", ns_add.targets)

        # 2. Combined short flags -ay in mix use
        ns_use = cli.parse_cli_args(p, ["mix", "use", "media-video/mpv", "vaapi", "-ay"])
        self.assertTrue(ns_use.apply)
        self.assertTrue(ns_use.yes)
        self.assertEqual(ns_use.flags, ["vaapi"])

        # 3. Completion engine skips already-negated USE flags
        comp = completions.compute_completions
        with mock.patch.object(portage, "query_package_use_flags", return_value=[("dvd", True, "DVD"), ("vaapi", False, "VAAPI")]):
            cands = [v for v, _ in comp(["mix", "use", "media-video/mpv", "-dvd"], "")]
            self.assertNotIn("dvd", cands)

        # 4. Completion engine honors standalone garden override without upstream parent
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            gtools = ctx.garden_root / "profiles/mixins/tools"
            gtools.mkdir(parents=True)
            (gtools / "packages").write_text("app-misc/only-garden\n", encoding="utf-8")
            pick_cands = [
                v for v, _ in comp(["--host", "box", "mix", "pick", "tools"], "", framework_root=ctx.framework_root, garden_root=ctx.garden_root)
            ]
            self.assertIn("app-misc/only-garden", pick_cands)
            self.assertNotIn("app-misc/mc", pick_cands)

            # 5. Glued -Hbox option works with plugin dispatch
            plug = ctx.garden_root / "plugins/hello"
            plug.parent.mkdir(parents=True, exist_ok=True)
            plug.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            plug.chmod(0o755)
            rc = cli._try_dispatch_plugin(p, [f"--garden={ctx.garden_root}", "-Hbox", "hello"])
            self.assertEqual(rc, 0)

    def test_inv_p4_ce20_write_host_network_config_preserves_valid_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            ht = ctx.garden_root / "hosts/box/host.toml"
            ht.write_text('top_key = "keep"\n\n[custom]\nnote = "line1\\nline2"\n[custom.sub]\nx = 1\n', encoding="utf-8")
            spec = system.resolve_host(ctx, "box")
            _quiet(mix_ops.write_host_network_config, ctx, spec, ssh_port=2222, open_tcp_ports=[], open_udp_ports=[], forward_policy="drop")
            parsed = tomllib.loads(ht.read_text(encoding="utf-8"))
            self.assertEqual(parsed["network"]["ssh_port"], 2222)
            self.assertEqual(parsed.get("top_key"), "keep")
            self.assertEqual(parsed["custom"]["note"], "line1\nline2")
            self.assertEqual(parsed["custom"]["sub"]["x"], 1)

    def test_inv_l6_ce21_service_normalization_and_option_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            (ctx.garden_root / "profiles/hosts/box/parent").write_text("locezos:mixins/hardening\n", encoding="utf-8")
            (ctx.garden_root / "hosts/box/services").write_text("-nftables-load\n", encoding="utf-8")
            entries = dict(system.collect_service_entries(system.resolve_host(ctx, "box"), "services"))
            self.assertTrue(entries.get("nftables-load.service"), "bare '-nftables-load' must disable 'nftables-load.service'")
            self.assertNotIn("nftables-load", entries)

            # Option-like unit '--help' must not become '-help' passed as flag
            (ctx.garden_root / "hosts/box/services").write_text("--help\n", encoding="utf-8")
            try:
                entries2 = system.collect_service_entries(system.resolve_host(ctx, "box"), "services")
            except (SystemExit, ValueError):
                entries2 = []
            self.assertFalse(any(u.startswith("-") for u, _ in entries2))

    def test_inv_d4_ce22_dirty_flag_no_false_positives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            (ctx.garden_root / "profiles/hosts/box/parent").write_text(
                "gentoo:default/linux/amd64/23.0/systemd\nlocezos:mixins/base\n", encoding="utf-8"
            )
            spec = system.resolve_host(ctx, "box")
            d = draft.HostDraft.load(ctx, spec)
            d.toggle_mixin("tools")
            d.toggle_mixin_package("tools", "app-misc/mc")
            d.toggle_mixin("tools")  # back to original active mixins
            before = _snapshot_tree(ctx.garden_root)
            diffs = d.diff_lines()
            _quiet(d.commit, ctx, spec)
            after = _snapshot_tree(ctx.garden_root)
            self.assertEqual(bool(diffs), before != after, f"diff_lines={diffs} disagreed with actual disk delta!")

    def test_inv_h2_ce23_probe_hardware_totality_hermeticity_and_nan_lint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # 1. Unreadable sysfs PCI node must not crash probe_hardware
            pci_dev = t / "sys/bus/pci/devices/0000:00:02.0"
            pci_dev.mkdir(parents=True)
            (pci_dev / "class").write_text("0x030000\n", encoding="utf-8")
            (pci_dev / "vendor").write_text("0x8086\n", encoding="utf-8")
            (pci_dev / "class").chmod(0o000)
            (t / "proc").mkdir()
            (t / "proc/cpuinfo").write_text("processor\t: 0\nvendor_id\t: GenuineIntel\nflags\t: sse sse2\n", encoding="utf-8")
            try:
                hw = hardware.probe_hardware("amd64", proc_root=t / "proc", sys_root=t / "sys", use_cpuid_bin=False)
            finally:
                (pci_dev / "class").chmod(0o644)
            # 2. Hermetic cpu_threads from synthetic 1-CPU proc_root
            self.assertEqual(hw.cpu_threads, 1)

            # 3. hardware.toml lint must reject ram_le:nan and string-typed mixins
            ctx = make_host_ctx(t / "repo", "box", split=True)
            (ctx.garden_root / "profiles/hardware.toml").write_text(
                '[bad]\nwhen = ["ram_le:nan", "ram_ge:inf"]\nmixins = "zram"\n', encoding="utf-8"
            )
            issues = mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False)
            self.assertTrue(len(issues) >= 2, f"Expected errors for nan/inf and string mixins, got {issues}")

    def test_inv_l4b_new_ce01_diamond_inheritance_parent_precedes_child(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            for name in ("mc", "ma", "mb"):
                (ctx.garden_root / f"profiles/mixins/{name}").mkdir(parents=True)
            (ctx.garden_root / "profiles/mixins/mc/etc").mkdir()
            (ctx.garden_root / "profiles/mixins/mc/etc/test.conf").write_text("PARENT_C\n", encoding="utf-8")
            (ctx.garden_root / "profiles/mixins/mc/services").write_text("foo.service\n", encoding="utf-8")
            (ctx.garden_root / "profiles/mixins/mc/packages").write_text("app-misc/c\n", encoding="utf-8")
            (ctx.garden_root / "profiles/mixins/ma/parent").write_text("../mc\n", encoding="utf-8")
            (ctx.garden_root / "profiles/mixins/ma/etc").mkdir()
            (ctx.garden_root / "profiles/mixins/ma/etc/test.conf").write_text("CHILD_A\n", encoding="utf-8")
            (ctx.garden_root / "profiles/mixins/ma/services").write_text("-foo.service\n", encoding="utf-8")
            (ctx.garden_root / "profiles/mixins/ma/packages").write_text("-app-misc/c\n", encoding="utf-8")
            (ctx.garden_root / "profiles/mixins/mb/parent").write_text("../mc\n", encoding="utf-8")
            prof = ctx.garden_root / "profiles/hosts/box"
            (prof / "parent").write_text(
                "gentoo:default/linux/amd64/23.0/systemd\n../../mixins/ma\n../../mixins/mb\n",
                encoding="utf-8",
            )

            spec = system.resolve_host(ctx, "box")
            self.assertEqual([p.name for p in spec.active_mixins], ["mc", "ma", "mb"])
            self.assertEqual(system.collect_etc_map(spec)[Path("test.conf")].read_text(encoding="utf-8"), "CHILD_A\n")
            self.assertTrue(dict(system.collect_service_entries(spec, "services"))["foo.service"])
            self.assertNotIn("app-misc/c", mix_ops.inherited_mixin_packages(spec))

            d = draft.HostDraft.load(ctx, spec)
            self.assertEqual(d._active_chain(), ["mc", "ma", "mb"])
            self.assertNotIn("app-misc/c", d.active_inherited_pkgs())

    def test_inv_c5_new_ce02_mix_use_cat_pkg_completion_no_typeerror(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            with mock.patch.object(completions, "_pkg_prefix", return_value=[("media-video/mpv", "Media player")]) as mp:
                out = completions.compute_completions(
                    ["mix", "use"], "media-video/mp", framework_root=ctx.framework_root, garden_root=ctx.garden_root
                )
            self.assertEqual(out, [("media-video/mpv", "Media player")])
            mp.assert_called_once_with("mp", cat="media-video", limit=0)

            real_out = completions.compute_completions(
                ["mix", "use"], "media-video/mp", framework_root=ctx.framework_root, garden_root=ctx.garden_root
            )
            self.assertIsInstance(real_out, list)

    def test_inv_p5_new_ce03_pms_prerelease_version_ordering(self) -> None:
        ordered = ["1.0_alpha1", "1.0_beta1", "1.0_pre1", "1.0_rc1", "1.0", "1.0_p1", "1.0_p1-r1", "2.8.0_beta1", "2.8.0"]
        keys = [portage._ver_key(v) for v in ordered]
        self.assertEqual(keys, sorted(keys))
        for lo, hi in zip(ordered, ordered[1:]):
            self.assertLess(portage._ver_key(lo), portage._ver_key(hi), f"PMS order violated: {lo} !< {hi}")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(os.uname().machine, "amd64")
            repo = t / "gentoo"
            pdir = repo / "app-admin/keepassxc"
            cdir = repo / "metadata/md5-cache/app-admin"
            pdir.mkdir(parents=True)
            cdir.mkdir(parents=True)
            (repo / "profiles/desc").mkdir(parents=True)
            (repo / "profiles/use.desc").write_text("final - Final release flag\nbetaonly - Beta flag\n", encoding="utf-8")
            (pdir / "keepassxc-2.8.0.ebuild").write_text("", encoding="utf-8")
            (pdir / "keepassxc-2.8.0_beta1.ebuild").write_text("", encoding="utf-8")
            (cdir / "keepassxc-2.8.0").write_text(f"IUSE=final\nKEYWORDS={arch}\n", encoding="utf-8")
            (cdir / "keepassxc-2.8.0_beta1").write_text(f"IUSE=betaonly\nKEYWORDS={arch}\n", encoding="utf-8")
            pdst = t / "portage"
            (pdst / "repos.conf").mkdir(parents=True)
            (pdst / "repos.conf/gentoo.conf").write_text(f"[gentoo]\nlocation = {repo}\n", encoding="utf-8")
            got = portage._fast_query_use_flags("app-admin/keepassxc", portage_dst=pdst)
            self.assertEqual([name for name, _, _ in (got or [])], ["final"])

    def test_inv_t4_new_ce04_init_from_preserves_explicit_forward_drop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "srcbox", split=True)
            (ctx.garden_root / "profiles/hosts/srcbox/parent").write_text(
                "gentoo:default/linux/amd64/23.0/systemd\nlocezos:mixins/hardening\nlocezos:mixins/containers\n",
                encoding="utf-8",
            )
            (ctx.garden_root / "hosts/srcbox/host.toml").write_text('[network]\nforward_policy = "drop"\n', encoding="utf-8")
            p = cli.build_parser()
            for target, extra in (("dstbox", ()), ("dstcls", ("--classic",))):
                ns = cli.parse_cli_args(p, ["seed", "host", target, "--from", "srcbox", "--ssh-port", "2222", "--portable", *extra])
                _quiet(cli.resolve_handler(ns.handler), ctx, ns)
                dst_vars = system.build_etc_template_vars(ctx, system.resolve_host(ctx, target))
                self.assertEqual(dst_vars["fwd_policy"], "drop")
                self.assertEqual(dst_vars["ssh_port"], "2222")

            ns_self_cls = cli.parse_cli_args(p, ["seed", "host", "srcbox", "--from", "srcbox", "--portable", "--classic", "--force"])
            _quiet(cli.resolve_handler(ns_self_cls.handler), ctx, ns_self_cls)
            ns_self_uni = cli.parse_cli_args(p, ["seed", "host", "dstbox", "--from", "dstbox", "--portable", "--force"])
            _quiet(cli.resolve_handler(ns_self_uni.handler), ctx, ns_self_uni)

    def test_inv_b7_new_ce05_reconcile_etc_manifest_bootstrap_includes_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx_base = make_host_ctx(base, "box", split=True)
            etc_root = base / "etc"
            etc_root.mkdir()
            manifest = base / "managed-etc.json"
            for nm in ("a.conf", "b.conf"):
                f = ctx_base.garden_root / f"hosts/box/etc/{nm}"
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(f"{nm}\n", encoding="utf-8")
                f.chmod(0o644)
            (etc_root / "a.conf").write_text("a.conf\n", encoding="utf-8")
            (etc_root / "a.conf").chmod(0o644)
            ctx = Context(ctx_base.framework_root, ctx_base.garden_root, etc_manifest_path=manifest)
            spec = system.resolve_host(ctx, "box")
            saved: dict[str, str] = {}
            orig_plan = layers.plan_etc
            with (
                mock.patch.object(layers, "plan_etc", side_effect=lambda c, s: orig_plan(c, s, etc_root=etc_root)),
                mock.patch.object(layers, "save_etc_manifest", side_effect=lambda p, f, sudo=True: saved.update(f)),
                mock.patch.object(layers, "run_etc_hooks"),
                mock.patch.object(system, "run"),
            ):
                _quiet(layers._reconcile_etc, ctx, spec, dry_run=False)
            self.assertIn("a.conf", saved)
            self.assertIn("b.conf", saved)

    def test_inv_h6_new_ce06_doctor_unread_news_permission_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            nd = t / "news"
            nd.mkdir()
            unread = nd / "news-gentoo.unread"
            unread.write_text("2026-01-01-test\n", encoding="utf-8")
            unread.chmod(0o000)
            try:
                with mock.patch.object(doctor, "Path", side_effect=lambda *a: nd if a == ("/var/lib/gentoo/news",) else Path(*a)):
                    self.assertIsNone(doctor._unread_news_count(t / "portage"))
            finally:
                unread.chmod(0o644)


def _make_modern_ctx(base: Path, host: str = "box") -> tuple[Context, Path]:
    ctx_base = make_host_ctx(base, host, split=True)
    etc_root = base / "etc"
    etc_root.mkdir(parents=True, exist_ok=True)
    manifest = base / "managed-etc.json"
    ctx = Context(ctx_base.framework_root, ctx_base.garden_root, etc_manifest_path=manifest)
    return ctx, etc_root


def _make_fake_age(base: Path) -> tuple[Path, Path]:
    fake_age = base / "fake-age"
    fake_age.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-d" ]; then\n'
        '  shift; while [ "$1" != "--" ] && [ $# -gt 0 ]; do shift; done; shift\n'
        '  sed -n \'2p\' "$1"\n'
        "  exit 0\n"
        "fi\n"
        "printf '%s\\n' '-----BEGIN AGE ENCRYPTED FILE-----'\n"
        "cat\n"
        "printf '\\n%s\\n' '-----END AGE ENCRYPTED FILE-----'\n",
        encoding="utf-8",
    )
    fake_age.chmod(0o755)
    key_path = base / "veil.key"
    key_path.write_text("AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ\n", encoding="utf-8")
    key_path.chmod(0o600)
    return fake_age, key_path


class TestModernOSInvariants(unittest.TestCase):
    """10 Phase-4 formal invariants (`INV-M4`..`INV-M8`, `INV-M11`..`INV-M15`) covering realm, veil, bouquet export, wish & bootstrap."""

    def test_inv_m4_realm_strict_schema_root_ban_and_injection_rejection(self) -> None:
        bad_configs = [
            {"users": {"root": {"sudo": "nopasswd"}}},
            {"system": {"unknown_key": "x"}},
            {"system": {"hostname": "-bad"}},
            {"system": {"hostname": "box\n"}},
            {"system": {"timezone": "../etc/passwd"}},
            {"system": {"timezone": "UTC\n"}},
            {"system": {"timezone": "/UTC"}},
            {"system": {"locale": "en_US;id"}},
            {"system": {"keymap": "us\n"}},
            {"system": {"kernel": "evil"}},
            {"users": {"-alice": {"shell": "/bin/sh"}}},
            {"users": {"alice;id": {"shell": "/bin/sh"}}},
            {"users": {"alice": {"groups": ["wheel,root"]}}},
            {"users": {"alice": {"shell": "bin/sh"}}},
            {"users": {"alice": {"shell": "/usr/bin/../etc/passwd"}}},
            {"users": {"alice": {"shell": "/usr/bin/fish/"}}},
            {"users": {"alice": {"shell": "/bin/sh;id"}}},
            {"users": {"alice": {"shell": "/bin/sh\n"}}},
            {"users": {"alice": {"sudo": "root"}}},
            {"users": {"alice": {"ssh_keys": ['command="id" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA']}}},
            {"users": {"alice": {"ssh_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA\nssh-ed25519 BBBB"]}}},
            {"users": {"alice": {"ssh_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA user\x00evil"]}}},
            {"users": {"alice": {"ssh_keys": ["github:../evil"]}}},
            {"users": {"alice": {"ssh_keys": ["github:-bad"]}}},
            {"storage": {"trim": "yes"}},
            {"storage": {"btrfs_snapshots": "auto"}},
            {"storage": {"btrfs_snapshots": "snapper"}},
        ]
        for cfg in bad_configs:
            issues = realm.lint_host_realm(cfg)
            self.assertTrue(any(sev == "ERROR" for sev, _ in issues), f"Expected ERROR for {cfg!r}, got {issues}")
            with self.assertRaises(ValueError):
                realm.render_realm_etc(cfg)

        # Malicious fetch_github output must be rejected
        for bad_resp in ('command="pwn" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA\n', "<html>404</html>\n", "ssh-ed25519 AAAA u\x00x\n"):
            with self.assertRaises(ValueError):
                realm.resolve_ssh_keys(["github:alice"], fetch_github=lambda _h, r=bad_resp: r)

    def test_inv_m5_realm_sudoers_visudo_authkeys_and_error_totality(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, etc_root = _make_modern_ctx(base)
            ht = ctx.garden_root / "hosts/box/host.toml"
            ht.write_text(
                '[system]\nhostname = "box"\ntimezone = "UTC"\n\n'
                '[users.alice]\nsudo = "wheel"\n\n'
                '[users.bob]\nsudo = "nopasswd"\n\n'
                '[users.carol]\nsudo = "none"\n',
                encoding="utf-8",
            )
            rendered = realm.render_realm_etc(tomllib.loads(ht.read_text(encoding="utf-8")))
            self.assertEqual(rendered["sudoers.d/90-locezos-alice"][1], 0o440)
            self.assertEqual(rendered["sudoers.d/90-locezos-bob"][1], 0o440)
            self.assertNotIn("sudoers.d/90-locezos-carol", rendered)

            # visudo missing -> RuntimeError, install never called
            calls: list[list[str]] = []
            with (
                mock.patch.object(shutil, "which", return_value=None),
                mock.patch.object(Path, "is_file", return_value=False),
                mock.patch.object(system, "run", side_effect=lambda cmd, **kw: calls.append(list(cmd))),
            ):
                with self.assertRaises(RuntimeError):
                    layers._install_bytes(etc_root / "sudoers.d/90-locezos-alice", b"alice ALL=(ALL:ALL) ALL\n", 0o440, sudo=True, validate_sudoers=True)
            self.assertEqual(calls, [])

            # visudo -cf fails -> ValueError, install never called
            def _fail_visudo(cmd, **kw):
                calls.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="syntax error")

            with mock.patch.object(shutil, "which", return_value="/usr/sbin/visudo"), mock.patch.object(system, "run", side_effect=_fail_visudo):
                with self.assertRaises(ValueError):
                    layers._install_bytes(etc_root / "sudoers.d/90-locezos-alice", b"BAD\n", 0o440, sudo=True, validate_sudoers=True)
            self.assertFalse(any(c[0] == "install" for c in calls))

            # authorized_keys marker preservation & idempotence
            k1 = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIManualTop top@box"
            k2 = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIManualBot bot@box"
            km = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIManagedNew new@box"
            existing = f"{k1}\n{realm.AUTH_KEYS_BEGIN}\nssh-ed25519 AAAAOLD old@box\n{realm.AUTH_KEYS_END}\n{k2}\n"
            merged = realm.merge_authorized_keys(existing, [km])
            self.assertIn(k1, merged)
            self.assertIn(k2, merged)
            self.assertIn(km, merged)
            self.assertNotIn("AAAAOLD", merged)
            self.assertEqual(realm.merge_authorized_keys(merged, [km]), merged)
            cleared = realm.merge_authorized_keys(merged, [])
            self.assertIn(k1, cleared)
            self.assertIn(k2, cleared)
            self.assertNotIn(realm.AUTH_KEYS_BEGIN, cleared)

            # CE-M4a: offline github:<handle> URLError must be wrapped as RuntimeError (caught cleanly by cli.py), never raw URLError
            with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
                with self.assertRaises(RuntimeError, msg="CE-M4a: offline github: fetch must raise RuntimeError, not raw URLError"):
                    realm.resolve_ssh_keys(["github:alice"])

            # CE-M4b: realm /etc files are unified into plan_etc (no out-of-band etc writes in plan_realm) and emit CONFLICT_DIR on dir target
            (etc_root / "hostname").mkdir(parents=True)
            spec = system.resolve_host(ctx, "box")
            acts = realm.plan_realm(ctx, spec, etc_root=etc_root, passwd_entries={"alice": {"home": str(base / "h/a"), "shell": "/bin/sh", "groups": ()}, "bob": {"home": str(base / "h/b"), "shell": "/bin/sh", "groups": ()}, "carol": {"home": str(base / "h/c"), "shell": "/bin/sh", "groups": ()}})
            self.assertFalse(any(a["kind"] == "etc" for a in acts), "realm.plan_realm must not emit out-of-band 'etc' writes")
            ediffs = layers.plan_etc(ctx, spec, etc_root=etc_root)
            self.assertTrue(any(c.action == "CONFLICT_DIR" and c.dst == etc_root / "hostname" for c in ediffs))
            self.assertFalse(any(c.action in ("NEW", "UPDATE") and c.dst.is_dir() for c in ediffs))

    def test_inv_m6_realm_storage_services_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx, _ = _make_modern_ctx(Path(tmp))
            (ctx.framework_root / "profiles/mixins/base/services").write_text("fstrim.timer\n", encoding="utf-8")
            ht = ctx.garden_root / "hosts/box/host.toml"
            ht.write_text("[storage]\ntrim = false\n", encoding="utf-8")
            spec = system.resolve_host(ctx, "box")
            entries = dict(layers._service_entries(spec, is_user=False))
            self.assertTrue(entries["fstrim.timer"], "[storage].trim=false must override base mixin fstrim.timer")

            # Host services file still overrides [storage]
            (ctx.garden_root / "hosts/box/services").write_text("fstrim.timer\n", encoding="utf-8")
            entries2 = dict(layers._service_entries(system.resolve_host(ctx, "box"), is_user=False))
            self.assertFalse(entries2["fstrim.timer"], "hosts/<host>/services must take precedence over [storage]")

            # Invalid host.toml must not crash service resolution
            ht.write_text('[storage]\ntrim = "invalid"\n', encoding="utf-8")
            self.assertIsInstance(layers._service_entries(system.resolve_host(ctx, "box"), is_user=False), list)

    def test_inv_m7_veil_name_containment_lint_and_inrepo_key_ban(self) -> None:
        for bad in ("", ".", "..", "a..b", "../evil", "a/b", "-flag", ".hidden", "tok\n", "tok\x00", "a" * 201):
            self.assertFalse(veil.is_valid_secret_name(bad), f"expected invalid secret name: {bad!r}")
            with self.assertRaises(ValueError):
                veil.validate_secret_name(bad)
        for good in ("wg0.key", "db-pass_1", "a"):
            self.assertTrue(veil.is_valid_secret_name(good))

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, _ = _make_modern_ctx(base)
            hdir = ctx.garden_root / "hosts/box"
            sdir = hdir / "secrets"
            sdir.mkdir()
            (hdir / "veil.pub").write_text("AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ\n", encoding="utf-8")
            (sdir / "plain.txt").write_text("SECRET=1\n", encoding="utf-8")
            (sdir / "fake.age").write_text("NOT_AGE_PLAINTEXT\n", encoding="utf-8")
            (sdir / "empty_armor.age").write_text("-----BEGIN AGE ENCRYPTED FILE-----\n   \n-----END AGE ENCRYPTED FILE-----\n", encoding="utf-8")
            (sdir / "trailing.age").write_text("-----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n-----END AGE ENCRYPTED FILE-----\nLEAK\n", encoding="utf-8")
            (sdir / "sub").mkdir()
            (sdir / "link.age").symlink_to(base)
            issues = veil.lint_secrets_dir(hdir)
            joined = "\n".join(msg for _, msg in issues)
            for needle in ("veil.pub:1", "plain.txt", "fake.age", "empty_armor.age", "trailing.age", "sub", "link.age"):
                self.assertIn(needle, joined)

            # Valid veil.pub + valid armored & binary ciphertexts -> spotless
            shutil.rmtree(sdir)
            sdir.mkdir()
            (hdir / "veil.pub").write_text("age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p\n", encoding="utf-8")
            (sdir / "armored.age").write_text("-----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n-----END AGE ENCRYPTED FILE-----\n", encoding="utf-8")
            (sdir / "binary.age").write_bytes(b"age-encryption.org/v1\n-> X25519 abc\n")
            self.assertEqual(veil.lint_secrets_dir(hdir), [])

            # init_veil refuses in-repo identity keys & SSH private keys
            spec = system.resolve_host(ctx, "box")
            for bad_kp in (ctx.garden_root / "veil.key", ctx.framework_root / "veil.key"):
                with self.assertRaises(ValueError):
                    veil.init_veil(ctx, spec, key_path=bad_kp, force=True)
            priv_ssh = base / "id_ed25519"
            priv_ssh.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                veil.init_veil(ctx, spec, ssh_pub=priv_ssh, force=True)

    def test_inv_m8_veil_reveal_permissions_containment_and_orphans(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, _ = _make_modern_ctx(base)
            fake_age, key_path = _make_fake_age(base)
            spec = system.resolve_host(ctx, "box")
            (spec.host_dir / "veil.pub").write_text("age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p\n", encoding="utf-8")
            veil.seal_secret(ctx, spec, "alpha", plaintext=b"SECRET_A", age_bin=str(fake_age))
            veil.seal_secret(ctx, spec, "beta", plaintext=b"SECRET_B", age_bin=str(fake_age))

            out_dir = base / "run_secrets"
            out_dir.mkdir(mode=0o755)
            ext_victim = base / "victim.txt"
            ext_victim.write_text("KEEP_ME\n", encoding="utf-8")
            (out_dir / "stale_file").write_text("OLD\n", encoding="utf-8")
            (out_dir / "stale_link").symlink_to(ext_victim)

            c1 = veil.reveal_secrets(ctx, spec, out_dir=out_dir, age_bin=str(fake_age), key_path=key_path)
            self.assertTrue(c1)
            self.assertEqual(stat.S_IMODE(out_dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((out_dir / "alpha").stat().st_mode), 0o400)
            self.assertEqual((out_dir / "alpha").read_text(encoding="utf-8").strip(), "SECRET_A")
            self.assertFalse((out_dir / "stale_file").exists())
            self.assertFalse((out_dir / "stale_link").is_symlink())
            self.assertEqual(ext_victim.read_text(encoding="utf-8"), "KEEP_ME\n")

            # Idempotent second run & only_name preserves sibling secrets
            self.assertFalse(veil.reveal_secrets(ctx, spec, out_dir=out_dir, age_bin=str(fake_age), key_path=key_path))
            self.assertFalse(veil.reveal_secrets(ctx, spec, out_dir=out_dir, age_bin=str(fake_age), key_path=key_path, only_name="alpha"))
            self.assertTrue((out_dir / "beta").is_file())

            # Symlinked out_dir or symlinked secret target rejected with ValueError
            sym_out = base / "sym_out"
            sym_out.symlink_to(out_dir)
            with self.assertRaises(ValueError):
                veil.reveal_secrets(ctx, spec, out_dir=sym_out, age_bin=str(fake_age), key_path=key_path)
            (out_dir / "alpha").unlink()
            (out_dir / "alpha").symlink_to(ext_victim)
            with self.assertRaises(ValueError):
                veil.reveal_secrets(ctx, spec, out_dir=out_dir, age_bin=str(fake_age), key_path=key_path)

            # CE-M6: regular-file out_dir or directory target out_dir/<name> must raise ValueError (never raw OSError)
            not_a_dir = base / "out_is_file"
            not_a_dir.write_text("hi", encoding="utf-8")
            with self.assertRaises(ValueError, msg="CE-M6: regular-file out_dir must raise ValueError"):
                veil.reveal_secrets(ctx, spec, out_dir=not_a_dir, age_bin=str(fake_age), key_path=key_path)
            dir_conflict = base / "dir_conflict"
            (dir_conflict / "alpha").mkdir(parents=True)
            with self.assertRaises(ValueError, msg="CE-M6: directory target out_dir/<name> must raise ValueError"):
                veil.reveal_secrets(ctx, spec, out_dir=dir_conflict, age_bin=str(fake_age), key_path=key_path)

    def test_inv_m11_bouquet_privacy_sanitization_and_zero_partial_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, _ = _make_modern_ctx(base)
            hdir = ctx.garden_root / "hosts/box"
            (hdir / "secrets").mkdir()
            (hdir / "secrets/tok.age").write_text("-----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n-----END AGE ENCRYPTED FILE-----\n", encoding="utf-8")
            (hdir / "etc").mkdir(exist_ok=True)
            (hdir / "etc/wg0.key").write_text("PRIVATE\n", encoding="utf-8")
            (hdir / "etc/id_ed25519").write_text("KEY\n", encoding="utf-8")
            (hdir / "etc/link.conf").symlink_to(base)
            (hdir / "etc/safe.conf").write_text("OK=1\n", encoding="utf-8")
            (hdir / "host.toml").write_text(
                '[system]\nhostname = "box"\n\n'
                '[users.alice]\ngroups = ["wheel"]\nshell = "/usr/bin/fish"\nsudo = "wheel"\n'
                'ssh_keys = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIRawKey raw@box", "github:alice"]\n\n'
                '[private]\nsecret = "strip_me"\n',
                encoding="utf-8",
            )
            spec = system.resolve_host(ctx, "box")

            # Clean export (dir + tar.gz) strips secrets, *.key, id_*, symlinks, raw SSH pubkeys & unknown tables
            out_dir, out_tar = base / "bq_dir", base / "bq.tar.gz"
            amber.export_bouquet(ctx, spec, out_dir)
            amber.export_bouquet(ctx, spec, out_tar)
            self.assertFalse((out_dir / "hosts/box/secrets").exists())
            self.assertFalse((out_dir / "hosts/box/etc/wg0.key").exists())
            self.assertFalse((out_dir / "hosts/box/etc/id_ed25519").exists())
            self.assertFalse((out_dir / "hosts/box/etc/link.conf").exists())
            sanitized = tomllib.loads((out_dir / "hosts/box/host.toml").read_text(encoding="utf-8"))
            self.assertNotIn("private", sanitized)
            self.assertEqual(sanitized["users"]["alice"]["ssh_keys"], ["github:alice"])
            with tarfile.open(out_tar, "r:gz") as tf:
                names = tf.getnames()
            self.assertFalse(any("secrets" in n or "wg0.key" in n or "id_ed25519" in n for n in names))

            # Privacy guard blocks PEM key, token, RFC1918 IP, UUID AND AGE-SECRET-KEY-* with zero partial output
            leaks = [
                ("ip", "hosts/box/etc/safe.conf", "server = 192.168.1.42\n"),
                ("pem", "hosts/box/etc/safe.conf", "-----BEGIN RSA PRIVATE KEY-----\nabc\n"),
                ("token", "hosts/box/etc/safe.conf", "token = ghp_1234567890abcdefghij1234567890\n"),
                ("uuid", "hosts/box/etc/safe.conf", "disk = 12345678-1234-1234-1234-123456789abc\n"),
                ("age_etc", "hosts/box/etc/safe.conf", "AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ\n"),
                ("age_pub", "hosts/box/veil.pub", "AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ\n"),
            ]
            for tag, rel, payload in leaks:
                target_f = ctx.garden_root / rel
                target_f.write_text(payload, encoding="utf-8")
                try:
                    if tag == "age_etc":
                        lint_hits = [i for i in mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False) if "safe.conf" in i[1]]
                        self.assertTrue(lint_hits, "CE-M2: lint_repo privacy guard must flag AGE-SECRET-KEY-* in hosts/*/etc/*")
                    for dest in (base / f"leak_{tag}_dir", base / f"leak_{tag}.tar.gz"):
                        with self.assertRaises(ValueError, msg=f"CE-M2/privacy: export_bouquet must block {tag}"):
                            amber.export_bouquet(ctx, spec, dest)
                        self.assertFalse(dest.exists(), f"Zero partial output violated for {dest}")
                finally:
                    if rel.endswith("safe.conf"):
                        target_f.write_text("OK=1\n", encoding="utf-8")
                    else:
                        target_f.unlink(missing_ok=True)

    def test_inv_m12_wish_toml_escaping_and_realm_lint_compliance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx, _ = _make_modern_ctx(Path(tmp))
            d = wish.WishDraft.create(ctx, host_name="starlight", preset="workstation", arch="amd64", portable=True, probe=False, detect_env=False)
            self.assertTrue(d.set_field("username", "luna")[0])
            self.assertTrue(d.set_field("ssh_port", "2222")[0])
            self.assertTrue(d.set_field("ssh_pubkey", 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKey "quoted" \\slash')[0])
            self.assertEqual(d.validate(), [])
            rendered = wish.render_host_toml(d)
            parsed = tomllib.loads(rendered)
            self.assertEqual(parsed["system"]["kernel"], "uki")
            self.assertEqual(parsed["network"]["ssh_port"], 2222)
            self.assertEqual(parsed["storage"], {"trim": True})
            self.assertEqual(realm.lint_host_realm(parsed), [])

            # CE-M1: every shell/ssh_pubkey rejected by realm.lint_host_realm MUST be rejected by WishDraft
            for bad_shell in ("/usr/bin/../etc/passwd", "/usr/bin/fish/"):
                d_bad = wish.WishDraft.create(ctx, host_name="starlight", preset="minimal", portable=True, probe=False, detect_env=False)
                d_bad.set_field("username", "luna")
                ok, _ = d_bad.set_field("user_shell", bad_shell)
                self.assertFalse(ok, f"CE-M1: WishDraft.set_field must reject invalid realm shell {bad_shell!r}")
                d_bad.user_shell = bad_shell
                self.assertTrue(d_bad.validate(), f"CE-M1: WishDraft.validate must reject invalid realm shell {bad_shell!r}")

            d_nul = wish.WishDraft.create(ctx, host_name="starlight", preset="minimal", portable=True, probe=False, detect_env=False)
            d_nul.set_field("username", "luna")
            nul_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA luna\x00evil"
            self.assertFalse(d_nul.set_field("ssh_pubkey", nul_key)[0], "CE-M1: WishDraft.set_field must reject NUL byte in ssh_pubkey")
            d_nul.ssh_pubkey = nul_key
            self.assertTrue(d_nul.validate(), "CE-M1: WishDraft.validate must reject NUL byte in ssh_pubkey")

    def test_inv_m13_wish_cancel_purity_and_existing_host_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx, _ = _make_modern_ctx(Path(tmp))
            before_fw, before_gd = _snapshot_tree(ctx.framework_root), _snapshot_tree(ctx.garden_root)
            d = wish.WishDraft.create(ctx, host_name="newbox", preset="server", portable=True, probe=False, detect_env=False)
            app = wish.WishWizardApp(None, ctx, d)
            for key in ("\t", "j", " ", "3", "j", "4", "q"):
                res = app.step_key(key)
            self.assertEqual(res, "cancel")
            self.assertEqual(_snapshot_tree(ctx.framework_root), before_fw)
            self.assertEqual(_snapshot_tree(ctx.garden_root), before_gd)

            # Non-TTY cmd_wish without --non-interactive performs zero disk writes
            ns = argparse.Namespace(wish_host="newbox", host="newbox", preset="minimal", arch="amd64", portable=True, binhost="official", with_overlays=False, non_interactive=False, force=False)
            with mock.patch.object(sys.stdin, "isatty", return_value=False), mock.patch.object(sys.stdout, "isatty", return_value=False):
                _quiet(wish.cmd_wish, ctx, ns)
            self.assertEqual(_snapshot_tree(ctx.garden_root), before_gd)

            # Existing host without --force must not overwrite host.toml
            ht = ctx.garden_root / "hosts/box/host.toml"
            ht.write_text('[network]\nssh_port = 2222\n', encoding="utf-8")
            d_ex = wish.WishDraft.create(ctx, host_name="box", preset="minimal", portable=True, probe=False, detect_env=False)
            with self.assertRaises(SystemExit):
                _quiet(wish.apply_wish, ctx, d_ex, force=False)
            self.assertEqual(ht.read_text(encoding="utf-8"), '[network]\nssh_port = 2222\n')

    def test_inv_m14_bootstrap_posix_hygiene_and_injection_rejection(self) -> None:
        bs = config.SCRIPTS_DIR / "bootstrap.sh"
        self.assertEqual(subprocess.run(["sh", "-n", str(bs)], capture_output=True).returncode, 0)
        for bad_args in (
            ["--host", "../evil", "--dry-run"],
            ["--host", "common", "--dry-run"],
            ["--host", "a..b", "--dry-run"],
            ["--host", "a\nb", "--dry-run"],
            ["--host", "-flag", "--dry-run"],
            ["--preset", ";id", "--dry-run"],
            ["--garden", "-oProxyCommand=id", "--dry-run"],
            ["--garden", "https://example.com/common.git", "--dry-run"],
            ["--locezos-url", "-flag", "--dry-run"],
        ):
            cp = subprocess.run(["sh", str(bs), *bad_args], capture_output=True, text=True)
            self.assertNotEqual(cp.returncode, 0, f"bootstrap.sh must reject {bad_args!r}")
        cp_ok = subprocess.run(
            ["sh", str(bs), "--dry-run", "--garden", "https://example.com/my-blooms.git", "--host", "starlight", "--preset", "desktop-niri"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp_ok.returncode, 0, cp_ok.stderr)
        self.assertIn("[dry-run]", cp_ok.stdout)
        self.assertIn("seed host starlight", cp_ok.stdout)
        self.assertIn("weave --bloom", cp_ok.stdout)
        cp_nw = subprocess.run(
            ["sh", str(bs), "--dry-run", "--no-weave", "--host", "starlight", "--preset", "minimal"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp_nw.returncode, 0, cp_nw.stderr)
        self.assertIn("--no-weave", cp_nw.stdout)
        self.assertNotIn("weave --bloom", cp_nw.stdout)

    def test_inv_m15_closure_29_modules_12_cmds_24_mixins_6_presets(self) -> None:
        # 1. Exactly 30 Python modules (incl. L2.5 kernel + grimoire + L3 pacman, zero chrono) with acyclic DAG and zero encapsulation violations
        py_mods = sorted(p.stem for p in config.PACKAGE_ROOT.glob("*.py"))
        self.assertEqual(len(py_mods), 30, f"Expected 30 modules, got {len(py_mods)}: {py_mods}")
        self.assertIn("grimoire", py_mods)
        self.assertIn("kernel", py_mods)
        self.assertIn("pacman", py_mods)
        self.assertNotIn("chrono", py_mods)
        t_proved = TestProvedInvariants()
        graph, func_local, priv_from, priv_attr = t_proved._scan_pkg_ast()
        self.assertEqual(len(graph), 30)
        l3_plus = {"portage", "pacman", "layers", "realm", "veil", "mixins"}
        self.assertTrue(
            graph["kernel"].isdisjoint(l3_plus),
            f"L2.5 kernel.py must never import L3+ modules: {sorted(graph['kernel'] & l3_plus)}",
        )
        self.assertNotIn("realm", graph.get("system", set()), "L2 system.py must never import L3 realm.py")
        self.assertNotIn("kernel", graph.get("system", set()), "L2 system.py must never import L2.5 kernel.py")
        self.assertEqual((func_local, priv_from, priv_attr), ([], [], []))

        # 2. Exactly 12 visible poetic top-level commands + hidden `completions`, all subcommands callable, 18 retired + `garden lock` rejected
        p = cli.build_parser()
        sub = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction))
        visible = tuple(k for k, v in completions.CLI_SCHEMA["subs"].items() if not v.get("hidden"))
        self.assertEqual(visible, _VISIBLE_CLI_CMDS)
        self.assertEqual(len(visible), 12)
        self.assertEqual({k for k, v in completions.CLI_SCHEMA["subs"].items() if v.get("hidden")}, {"completions"})
        self.assertNotIn("completions", p.format_help())
        self.assertEqual([v for v, _ in completions.compute_completions([], "")], list(_VISIBLE_CLI_CMDS))
        for path, h in _iter_parser_handlers(p):
            self.assertTrue(callable(cli.resolve_handler(h)), f"{' '.join(path)} -> {h} not callable")
        for retired in _RETIRED_CLI_CMDS:
            self.assertNotIn(retired, sub.choices)
        bloom_targets = [v for v, _ in completions.compute_completions(["bloom"], "")]
        self.assertIn("realm", bloom_targets)
        self.assertIn("veil", bloom_targets)
        bloom_opts = [v for v, _ in completions.compute_completions(["bloom"], "--")]
        for opt in ("--weave", "--diff"):
            self.assertIn(opt, bloom_opts)
        for gone in ("--no-ring", "--note"):
            self.assertNotIn(gone, bloom_opts)
        self.assertEqual({v for v, _ in completions.compute_completions(["weave"], "")}, {"profile", "world", "sync", "crossdev"})
        self.assertIn("--bloom", [v for v, _ in completions.compute_completions(["weave"], "--")])
        self.assertIn("list", [v for v, _ in completions.compute_completions(["mix"], "")])
        self.assertEqual({v for v, _ in completions.compute_completions(["status"], "")}, {"drift", "probe", "context"})
        self.assertEqual({v for v, _ in completions.compute_completions(["doctor"], "")}, {"check", "lint", "verify"})
        self.assertEqual(
            {v for v, _ in completions.compute_completions(["garden"], "")},
            {"status", "doctor", "bloom", "update", "clone", "link", "deploy", "export", "migrate"},
        )
        migrate_opts = [v for v, _ in completions.compute_completions(["garden", "migrate"], "-")]
        for opt in ("--dry-run", "--show-compiled", "--prune-legacy", "--out", "--json"):
            self.assertIn(opt, migrate_opts)
        self.assertIn("--unified", [v for v, _ in completions.compute_completions(["seed", "host"], "--u")])
        self.assertIn("--classic", [v for v, _ in completions.compute_completions(["seed", "host"], "--c")])
        self.assertIn("--classic", [v for v, _ in completions.compute_completions(["wish"], "--c")])
        export_opts = [v for v, _ in completions.compute_completions(["garden", "export"], "--")]
        self.assertIn("--single-file", export_opts)
        self.assertNotIn("--no-lock", export_opts)

        # 3. Exactly 24 upstream mixins & 6 presets passing strict lint + tailscale UDP 41641 auto-open
        real_ctx = Context(config.REPO_ROOT, config.REPO_ROOT)
        up_mixins = mixins.discover_mixins(real_ctx)
        self.assertEqual(len(up_mixins), 24)
        self.assertEqual(sum(m.tier == "core" and not m.overlays for m in up_mixins.values()), 12)
        self.assertEqual(sum(m.tier == "desktop" and not m.overlays for m in up_mixins.values()), 4)
        self.assertEqual(sum(m.tier == "extra" and bool(m.overlays) for m in up_mixins.values()), 8)
        self.assertEqual(mixins.lint_repo(real_ctx, config.REPO_ROOT, is_upstream=True), [])

        presets, _ = config.load_presets(config.REPO_ROOT, config.REPO_ROOT)
        self.assertEqual(len(presets), 6)
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "hosts").mkdir()
            (t / "profiles/hosts").mkdir(parents=True)
            (t / "profiles/repo_name").write_text("audit-garden\n", encoding="utf-8")
            gctx = Context(config.REPO_ROOT, t)
            for pname in sorted(presets):
                ns_c = cli.parse_cli_args(p, ["seed", "host", f"h-{pname}", "--portable", "--arch", "amd64", "--preset", pname, "--classic", "--with-overlays"])
                _quiet(cli.resolve_handler(ns_c.handler), gctx, ns_c)
                ns_u = cli.parse_cli_args(p, ["seed", "host", f"u-{pname}", "--portable", "--arch", "amd64", "--preset", pname])
                _quiet(cli.resolve_handler(ns_u.handler), gctx, ns_u)
            self.assertEqual(mixins.lint_repo(gctx, t, is_upstream=False), [])
            # tailscale + hardening auto-opens UDP 41641 in nftables.conf.tmpl
            (t / "profiles/hosts/h-minimal/parent").write_text(
                "gentoo:default/linux/amd64/23.0/systemd\nlocezos:mixins/hardening\nlocezos:mixins/tailscale\n",
                encoding="utf-8",
            )
            nft = system.read_etc_content(
                gctx,
                system.resolve_host(gctx, "h-minimal"),
                config.REPO_ROOT / "profiles/mixins/hardening/etc/nftables.conf.tmpl",
            ).decode("utf-8")
            self.assertIn("udp dport 41641 accept", nft)


def _reverse_dict(obj: object) -> object:
    return {k: _reverse_dict(obj[k]) for k in reversed(list(obj))} if isinstance(obj, dict) else obj


def _make_pure_unified_host(base: Path, host: str = "uni", data: dict | None = None) -> tuple[Context, Path, dict]:
    ctx, _ = _make_modern_ctx(base, host="seed")
    hdir = ctx.garden_root / "hosts" / host
    hdir.mkdir(parents=True, exist_ok=True)
    manifest = data if data is not None else {
        "host": {"arch": "amd64", "mixins": ["base", "tools"]},
        "hardware": {"cpu_flags": ["aes", "avx2"], "video_cards": ["amdgpu"], "make_jobs": 8},
        "portage": {"emerge_jobs": 4, "v3": True, "binhost": "official", "packages": ["app-misc/jq"], "use": {"media-video/mpv": ["vaapi"]}, "eselect": {"editor": "vi"}},
        "services": {"enable": ["sshd.service"]},
        "system": {"hostname": host, "timezone": "UTC", "locale": "en_US.UTF-8", "keymap": "us", "kernel": "bin"},
        "users": {"alice": {"groups": ["wheel"], "shell": "/usr/bin/fish", "sudo": "wheel", "ssh_keys": ["github:alice"]}},
        "network": {"ssh_port": 2222, "open_tcp_ports": [443], "forward_policy": "drop"},
        "storage": {"trim": True},
        "etc": {"motd": {"content": "hello\nworld\n", "mode": "0644"}},
    }
    (hdir / "host.toml").write_text(grimoire.dump_host_toml(manifest), encoding="utf-8")
    return ctx, hdir, manifest


class TestGrimoireInvariants(unittest.TestCase):
    """6 Phase-5 formal invariants (`INV-G1`..`INV-G6`) verifying single-file `host.toml` (`grimoire.py`) & Wave 5B wiring."""

    def test_inv_g1_compile_determinism_and_portage_profile_syntax(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _ = _make_pure_unified_host(base, "uni")
            (hdir / "assets").mkdir()
            (hdir / "assets/app.conf").write_text("KEY=1\n", encoding="utf-8")
            manifest = {
                "host": {"arch": "amd64", "mixins": ["base", "tools"]},
                "hardware": {"cpu_flags": ["aes", "avx2"], "video_cards": ["amdgpu", "radeonsi"], "input_devices": ["libinput"], "make_jobs": 8},
                "portage": {
                    "emerge_jobs": 4,
                    "v3": True,
                    "binhost": "ustc",
                    "mirror": "ustc",
                    "l10n": ["en"],
                    "packages": ["app-misc/zeta", "app-misc/alpha::guru", "app-misc/beta::locez"],
                    "exclude": ["app-misc/mc"],
                    "overlays": {"zebra": "https://example.invalid/z.git", "guru": "https://example.invalid/g.git"},
                    "use": {"z/b": ["vulkan", "-dvd", "vaapi"], "a/z": ["-x", "a"]},
                    "keywords": {"*/*::locez": "~amd64", "app-misc/custom": ["~amd64"]},
                    "mask": ["z/broken", "a/broken"],
                    "make_conf": {"Z_VAR": "1", "FEATURES": "ccache"},
                    "make_defaults": {"Z_DEF": "1", "USE": "wayland"},
                    "eselect": {"zmod": "1", "amod": "2"},
                },
                "services": {"enable": ["sshd"], "disable": ["bluetooth"], "user_enable": ["pipewire"]},
                "etc": {"z.conf": {"content": "z\n"}, "a.conf": {"source": "assets/app.conf"}},
            }
            c1 = grimoire.compile_host_manifest(ctx, "uni", manifest)
            c2 = grimoire.compile_host_manifest(ctx, "uni", _reverse_dict(manifest))  # type: ignore[arg-type]
            self.assertEqual(c1, c2, "compile_host_manifest must be deterministic across repeated calls & dict key order")

            # Compiled profile files must pass strict Gentoo Portage profile syntax lint with 0 issues
            pdir = ctx.garden_root / "profiles/hosts/uni_compiled"
            pdir.mkdir(parents=True)
            for rel, payload in c1.profile_files.items():
                (pdir / rel).write_bytes(payload)
            prof_issues: list[tuple[str, str, str]] = []
            mixins._lint_profile_dir(ctx, ctx.garden_root, pdir, prof_issues)
            self.assertEqual(prof_issues, [], f"Compiled profile failed Portage profile lint: {prof_issues}")

            # Packages strips ::overlay in profile packages; 00-overlays is comment-documented & deduplicated
            pkg_lines = [ln for ln in c1.profile_files["packages"].decode("utf-8").splitlines() if ln and not ln.startswith("#")]
            self.assertIn("app-misc/alpha", pkg_lines)
            self.assertIn("-app-misc/mc", pkg_lines)
            self.assertFalse(any("::" in ln or "*" in ln for ln in pkg_lines))
            kw_text = c1.portage_files["package.accept_keywords/00-overlays"].decode("utf-8")
            self.assertTrue(kw_text.splitlines()[0].startswith("# "))
            self.assertIn("# Declared package keywords from host.toml", kw_text)
            self.assertIn("app-misc/alpha::guru ~amd64", kw_text)
            self.assertIn("*/*::locez ~amd64", kw_text)
            self.assertNotIn("app-misc/beta::locez", kw_text, "explicit */*::locez must suppress redundant single-pkg keyword")

            # Forbidden Portage profile syntax MUST be rejected by lint_unified_manifest & compile_host_manifest
            bad_manifests = [
                {"host": {"arch": "amd64"}, "portage": {"packages": ["*/*"]}},
                {"host": {"arch": "amd64"}, "portage": {"packages": ["*/foo"]}},
                {"host": {"arch": "amd64"}, "portage": {"packages": ["-app-misc/mc"]}},
                {"host": {"arch": "amd64"}, "portage": {"exclude": ["*/*"]}},
                {"host": {"arch": "amd64"}, "portage": {"mask": ["*/broken"]}},
                {"host": {"arch": "amd64"}, "portage": {"use": {"*/*": ["vaapi"]}}},
                {"host": {"arch": "amd64"}, "portage": {"use": {"*/mpv": ["vaapi"]}}},
                {"host": {"arch": "amd64"}, "portage": {"use": {"media-video/mpv:0": ["vaapi"]}}},
                {"host": {"arch": "amd64"}, "portage": {"use": {"media-video/mpv": ["VIDEO_CARDS:amdgpu"]}}},
                {"host": {"arch": "amd64"}, "portage": {"use": {"media-video/mpv": ["VIDEO_CARDS: amdgpu"]}}},
                {"host": {"arch": "amd64"}, "portage": {"keywords": {"*/*": "~amd64"}}},
                {"host": {"arch": "amd64"}, "portage": {"keywords": {"*/foo::guru": "~amd64"}}},
                {"host": {"arch": "amd64"}, "portage": {"make_defaults": {"bad_lower": "1"}}},
                {"host": {"arch": "amd64"}, "portage": {"make_defaults": {"USE": 'unclosed"'}}},
                {"host": {"arch": "amd64"}, "portage": {"base_profile": "../../etc/passwd"}},
            ]
            for bm in bad_manifests:
                issues = grimoire.lint_unified_manifest(bm)
                self.assertTrue(any(s == "ERROR" for s, _ in issues), f"Expected ERROR for forbidden Portage syntax: {bm!r}")
                with self.assertRaises(ValueError, msg=f"compile_host_manifest must reject {bm!r}"):
                    grimoire.compile_host_manifest(ctx, "uni", bm)

    def test_inv_g2_etc_mutex_containment_modes_and_privacy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _ = _make_pure_unified_host(base, "uni")
            outside = base / "outside"
            outside.mkdir()
            (outside / "secret.conf").write_text("OUTSIDE\n", encoding="utf-8")
            (hdir / "assets").mkdir()
            (hdir / "assets/exec.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
            (hdir / "assets/exec.sh").chmod(0o777)
            (hdir / "assets/cfg.conf.tmpl").write_text("h=$host p=$ssh_port\n", encoding="utf-8")
            (hdir / "assets/cfg.conf.tmpl").chmod(0o640)
            (hdir / "assets/leaf_escape").symlink_to(outside / "secret.conf")
            (hdir / "esc_dir").symlink_to(outside)

            # 1. Mutual exclusion, invalid modes, duplicate .tmpl targets, traversal & symlink escape
            bad_etc_cases = [
                {"a.conf": {"content": "x", "source": "assets/exec.sh"}},
                {"a.conf": {}},
                {"a.conf": {"mode": "0644"}},
                {"a.conf": {"content": 123}},
                {"a.conf": {"content": "x", "mode": "0999"}},
                {"a.conf": {"content": "x", "mode": 644}},
                {"a.conf": {"content": "x", "mode": True}},
                {"a.conf": {"content": "x"}, "a.conf.tmpl": {"content": "y"}},
                {"../escape.conf": {"content": "x"}},
                {"/etc/passwd": {"content": "x"}},
                {"sub/../escape.conf": {"content": "x"}},
                {"sub/./a.conf": {"content": "x"}},
                {"a\\b.conf": {"content": "x"}},
                {"dir/": {"content": "x"}},
                {"bad\x00.conf": {"content": "x"}},
                {"bad\n.conf": {"content": "x"}},
                {".tmpl": {"content": "x"}},
                {"s.conf": {"source": "../outside/secret.conf"}},
                {"s.conf": {"source": "/etc/passwd"}},
                {"s.conf": {"source": "assets/missing.conf"}},
                {"s.conf": {"source": "assets/leaf_escape"}},
                {"s.conf": {"source": "esc_dir/secret.conf"}},
            ]
            for etc_tbl in bad_etc_cases:
                dm = {"host": {"arch": "amd64", "mixins": ["base"]}, "etc": etc_tbl}
                issues = grimoire.lint_unified_manifest(dm, host_dir=hdir)
                self.assertTrue(any(s == "ERROR" for s, _ in issues), f"Expected ERROR for bad [etc]: {etc_tbl!r}")
                with self.assertRaises(ValueError, msg=f"compile_host_manifest must reject bad [etc]: {etc_tbl!r}"):
                    grimoire.compile_host_manifest(ctx, "uni", dm)

            # 2. Octal mode & 0o755 inheritance / override + .tmpl rendering
            good_etc = {
                "host": {"arch": "amd64", "mixins": ["base"]},
                "network": {"ssh_port": 2222},
                "etc": {
                    "profile.d/exec.sh": {"source": "assets/exec.sh"},
                    "profile.d/restricted.sh": {"source": "assets/exec.sh", "mode": "0600"},
                    "sudoers.d/90-test": {"content": "alice ALL=(ALL) ALL\n", "mode": "0440"},
                    "app/masked.conf": {"content": "ok\n", "mode": "4777"},
                    "app/cfg.conf": {"source": "assets/cfg.conf.tmpl"},
                    "app/inline.conf.tmpl": {"content": "host=$host port=$ssh_port\n"},
                },
            }
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(good_etc), encoding="utf-8")
            compiled = grimoire.compile_host_manifest(ctx, "uni", good_etc)
            self.assertEqual(compiled.inline_etc["profile.d/exec.sh"][1], 0o755)
            self.assertEqual(compiled.inline_etc["profile.d/restricted.sh"][1], 0o600)
            self.assertEqual(compiled.inline_etc["sudoers.d/90-test"][1], 0o440)
            self.assertEqual(compiled.inline_etc["app/masked.conf"][1], 0o755)
            self.assertEqual(compiled.inline_etc["app/cfg.conf"][1], 0o640)
            self.assertIn("app/cfg.conf", compiled.etc_templates)
            self.assertIn("app/inline.conf", compiled.etc_templates)
            etc_root = base / "live_etc"
            etc_root.mkdir()
            by_rel = {
                ch.dst.relative_to(etc_root).as_posix(): ch
                for ch in layers.plan_etc(ctx, system.resolve_host(ctx, "uni"), etc_root=etc_root)
            }
            self.assertEqual(by_rel["app/cfg.conf"].content, b"h=uni p=2222\n")
            self.assertEqual(by_rel["app/inline.conf"].content, b"host=uni port=2222\n")
            self.assertEqual(by_rel["profile.d/restricted.sh"].mode, 0o600)

            # 3. Privacy scanning of BOTH inline content AND external source files in lint_repo & export_bouquet
            leaks = (
                ("ip", "gateway = 192.168.1.42\n"),
                ("pem", "-----BEGIN RSA PRIVATE KEY-----\nabc\n"),
                ("token", "tok = ghp_1234567890abcdefghij1234567890\n"),
                ("uuid", "disk = 12345678-1234-1234-1234-123456789abc\n"),
                ("age", "AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ\n"),
            )
            for tag, payload in leaks:
                d_in = {"host": {"arch": "amd64", "mixins": ["base"]}, "etc": {"app.conf": {"content": payload}}}
                (hdir / "host.toml").write_text(grimoire.dump_host_toml(d_in), encoding="utf-8")
                self.assertTrue(
                    any(s == "WARN" and "hosts/uni/host.toml" in loc for s, loc, _ in mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False)),
                    f"lint_repo missed inline [etc] {tag} leak",
                )
                for dest in (base / f"bq_in_{tag}", base / f"bq_in_{tag}.tar.gz"):
                    with self.assertRaises(ValueError, msg=f"export_bouquet missed inline {tag} leak"):
                        amber.export_bouquet(ctx, system.resolve_host(ctx, "uni"), dest)
                    self.assertFalse(dest.exists())

                (hdir / "assets/leak.conf").write_text(payload, encoding="utf-8")
                d_src = {"host": {"arch": "amd64", "mixins": ["base"]}, "etc": {"app.conf": {"source": "assets/leak.conf"}}}
                (hdir / "host.toml").write_text(grimoire.dump_host_toml(d_src), encoding="utf-8")
                self.assertTrue(
                    any(s == "WARN" and "assets/leak.conf" in loc for s, loc, _ in mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False)),
                    f"lint_repo missed [etc].source {tag} leak",
                )
                for dest in (base / f"bq_src_{tag}", base / f"bq_src_{tag}.tar.gz"):
                    with self.assertRaises(ValueError, msg=f"export_bouquet missed [etc].source {tag} leak"):
                        amber.export_bouquet(ctx, system.resolve_host(ctx, "uni"), dest)
                    self.assertFalse(dest.exists())

            # 4. CE-G4: symlinked parent directory -> secrets/ MUST NOT leak files under secrets/ in export_bouquet
            (hdir / "secrets").mkdir()
            (hdir / "secrets/plain.txt").write_text("TOP_SECRET_PLAIN\n", encoding="utf-8")
            (hdir / "link_to_sec").symlink_to(hdir / "secrets")
            d_sec = {"host": {"arch": "amd64", "mixins": ["base"]}, "etc": {"leak.conf": {"source": "link_to_sec/plain.txt"}}}
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(d_sec), encoding="utf-8")
            bq_sec = base / "bq_sec_dir"
            try:
                res = amber.export_bouquet(ctx, system.resolve_host(ctx, "uni"), bq_sec)
            except ValueError:
                self.assertFalse(bq_sec.exists())
            else:
                self.assertFalse(
                    any("secrets/" in f for f in res["files"]) or (bq_sec / "hosts/uni/secrets/plain.txt").exists(),
                    f"CE-G4: export_bouquet leaked secrets/ via symlinked parent dir in [etc].source: {res['files']}",
                )

    def test_inv_g3_zero_shell_injection_and_jobs_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, _, _ = _make_pure_unified_host(base, "uni")
            marker = base / "pwn_marker"

            # 1. Standard injection vectors in [hardware], [portage.make_conf], [portage.make_defaults]
            bad_cases = [
                {"host": {"arch": "amd64"}, "hardware": {"cpu_flags": ["$(id)"]}},
                {"host": {"arch": "amd64"}, "hardware": {"video_cards": ["amdgpu;id"]}},
                {"host": {"arch": "amd64"}, "hardware": {"input_devices": ["libinput`id`"]}},
                {"host": {"arch": "amd64"}, "portage": {"l10n": ['en" ; id']}},
                {"host": {"arch": "amd64"}, "portage": {"binhost": "official;id"}},
                {"host": {"arch": "amd64"}, "portage": {"mirror": "https://example.invalid/$(id)"}},
                {"host": {"arch": "amd64"}, "portage": {"mirror": "https://example.invalid/a;id"}},
                {"host": {"arch": "amd64"}, "portage": {"make_conf": {"FEATURES": "$(id)"}}},
                {"host": {"arch": "amd64"}, "portage": {"make_conf": {"FEATURES": "`id`"}}},
                {"host": {"arch": "amd64"}, "portage": {"make_conf": {"FEATURES": 'a"; id #'}}},
                {"host": {"arch": "amd64"}, "portage": {"make_conf": {"FEATURES": "a\nid"}}},
                {"host": {"arch": "amd64"}, "portage": {"make_conf": {"FEATURES": "a\x00b"}}},
                {"host": {"arch": "amd64"}, "portage": {"make_defaults": {"USE": "$(id)"}}},
                {"host": {"arch": "amd64"}, "portage": {"make_defaults": {"USE": "`id`"}}},
                {"host": {"arch": "amd64"}, "portage": {"make_defaults": {"USE": 'a"; id #'}}},
                {"host": {"arch": "amd64"}, "portage": {"make_defaults": {"USE": "a\nid"}}},
                # Strict jobs bounds & bool rejection
                {"host": {"arch": "amd64"}, "hardware": {"make_jobs": True}},
                {"host": {"arch": "amd64"}, "hardware": {"make_jobs": False}},
                {"host": {"arch": "amd64"}, "hardware": {"make_jobs": 0}},
                {"host": {"arch": "amd64"}, "hardware": {"make_jobs": -2}},
                {"host": {"arch": "amd64"}, "hardware": {"make_jobs": "4"}},
                {"host": {"arch": "amd64"}, "hardware": {"make_jobs": 4}, "portage": {"emerge_jobs": True}},
                {"host": {"arch": "amd64"}, "hardware": {"make_jobs": 4}, "portage": {"emerge_jobs": False}},
                {"host": {"arch": "amd64"}, "hardware": {"make_jobs": 4}, "portage": {"emerge_jobs": 0}},
                {"host": {"arch": "amd64"}, "hardware": {"make_jobs": 4}, "portage": {"emerge_jobs": -1}},
                {"host": {"arch": "amd64"}, "hardware": {"make_jobs": 4}, "portage": {"emerge_jobs": 5}},
                {"host": {"arch": "arm64"}, "portage": {"v3": True}},
                {"host": {"arch": "amd64"}, "portage": {"v3": 1}},
            ]
            for bm in bad_cases:
                issues = grimoire.lint_unified_manifest(bm)
                self.assertTrue(any(s == "ERROR" for s, _ in issues), f"Expected ERROR for {bm!r}")
                with self.assertRaises(ValueError):
                    grimoire.compile_host_manifest(ctx, "uni", bm)

            # 2. CE-G1: backslash escape-out-of-double-quotes shell injection in make_conf & make_defaults
            for sec in ("make_conf", "make_defaults"):
                bs_manifest = {
                    "host": {"arch": "amd64", "mixins": ["base"]},
                    "portage": {sec: {"AAA_SAFE": "foo\\", "BBB_EXEC": f"; touch {marker} #"}},
                }
                bs_issues = grimoire.lint_unified_manifest(bs_manifest)
                self.assertTrue(
                    any(s == "ERROR" for s, _ in bs_issues),
                    f"CE-G1: lint_unified_manifest accepted backslash shell injection in [portage.{sec}]: {bs_manifest!r}",
                )
                with self.assertRaises(ValueError, msg=f"CE-G1: compile_host_manifest accepted backslash injection in {sec}"):
                    c_bad = grimoire.compile_host_manifest(ctx, "uni", bs_manifest)
                    payload = (c_bad.portage_files["make.conf"] if sec == "make_conf" else c_bad.profile_files["make.defaults"]).decode("utf-8")
                    subprocess.run(["sh", "-c", payload], check=False, capture_output=True)
                self.assertFalse(marker.exists(), f"CE-G1: compiled {sec} executed injected touch command!")

            # 3. CE-G2: emerge_jobs > default make_jobs (2) when make_jobs is omitted
            omitted_mj = {"host": {"arch": "amd64"}, "portage": {"emerge_jobs": 8}}
            omitted_issues = grimoire.lint_unified_manifest(omitted_mj)
            self.assertTrue(
                any(s == "ERROR" for s, _ in omitted_issues),
                "CE-G2: emerge_jobs=8 with omitted make_jobs (default=2) must be rejected so 1 <= emerge_jobs <= make_jobs holds",
            )
            with self.assertRaises(ValueError, msg="CE-G2: compile_host_manifest must reject emerge_jobs > default make_jobs"):
                grimoire.compile_host_manifest(ctx, "uni", omitted_mj)

    def test_inv_g4_dump_host_toml_lossless_roundtrip_totality(self) -> None:
        samples = [
            {
                "host": {"arch": "amd64", "mixins": ["base", "tools"]},
                "hardware": {"cpu_flags": ["aes", "avx2"], "make_jobs": 8},
                "portage": {"base_profile": config.BASE_PROFILE["amd64"], "emerge_jobs": 4, "v3": True, "binhost": "official", "packages": ["app-misc/jq"], "use": {"media-video/mpv": ["vaapi", "-dvd"]}, "keywords": {"*/*::locez": "~amd64"}, "eselect": {"editor": "vi"}},
                "services": {"enable": ["sshd.service"]},
                "system": {"hostname": "uni", "timezone": "UTC", "locale": "en_US.UTF-8", "keymap": "us"},
                "users": {"alice": {"groups": ["wheel"], "shell": "/usr/bin/fish", "sudo": "wheel", "ssh_keys": ['ssh-ed25519 AAAA "quoted" \\path']}},
                "network": {"ssh_port": 2222, "open_tcp_ports": [80, 443], "open_udp_ports": ["61001-61999"], "forward_policy": "drop"},
                "storage": {"trim": True},
                "etc": {
                    "a/b.conf": {"content": "line1\nline2\n", "mode": "0644"},
                    "sysctl.d/99-bbr.conf": {"content": "net.ipv4.tcp_congestion_control = bbr\n"},
                    'weird "quoted"\\key.conf': {"content": "ctrl:\r\n\x00\x07\x1f\x7f\tend\nunicode: ✿ 中文\n"},
                },
            },
            {"a": {"b": {}}, "c": {}, "dotted.key": {"nested.sub": {"x": 0, "neg": -7, "flag": False}}},
            # CE-G3: multiline strings ending in triple quotes (e.g. Python docstrings in [etc."..."])
            {"host": {"arch": "amd64"}, "etc": {"profile.d/doc.py": {"content": 'def f():\n    """doc"""'}}},
            {"host": {"arch": "amd64"}, "etc": {"a/b.conf": {"content": 'a\n"""'}}},
            {"host": {"arch": "amd64"}, "etc": {"a/b.conf": {"content": 'a\n""""""'}}},
            {"host": {"arch": "amd64"}, "etc": {"a/b.conf": {"content": 'a\n\\"""'}}},
        ]
        for idx, sample in enumerate(samples):
            try:
                dumped = grimoire.dump_host_toml(sample)
            except ValueError as exc:
                self.fail(f"CE-G3: dump_host_toml failed lossless round-trip on sample #{idx} ({sample!r}): {exc}")
            parsed = tomllib.loads(dumped)
            self.assertEqual(parsed, sample)
            self.assertEqual(grimoire.dump_host_toml(parsed), dumped, "dump_host_toml must be canonically idempotent")

    def test_inv_g5_distill_threshold_compilation_parity_and_prune_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, _ = _make_modern_ctx(base, host="legacy")
            # Also add a sibling host in profiles.desc to verify no prefix collision on prune
            desc = ctx.garden_root / "profiles/profiles.desc"
            desc.write_text(desc.read_text(encoding="utf-8") + "amd64   hosts/legacy-02       exp\n", encoding="utf-8")
            hdir, pdir = ctx.garden_root / "hosts/legacy", ctx.garden_root / "profiles/hosts/legacy"
            (pdir / "packages").write_text("app-misc/ripgrep\n-app-misc/mc\n", encoding="utf-8")
            (pdir / "package.use").write_text("media-video/mpv vaapi -dvd\n", encoding="utf-8")
            (pdir / "package.mask").write_text("app-misc/bad\n", encoding="utf-8")
            (pdir / "make.defaults").write_text('CPU_FLAGS_X86="aes avx2"\nVIDEO_CARDS="-* amdgpu"\nUSE="wayland"\n', encoding="utf-8")
            (hdir / "make.conf").write_text('MAKEOPTS="-j8 -l8"\nEMERGE_DEFAULT_OPTS="--jobs 4 --load-average=8 --ask --verbose"\nFEATURES="ccache"\n', encoding="utf-8")
            (hdir / "repos.conf").mkdir()
            (hdir / "repos.conf/guru.conf").write_text("[guru]\nlocation = /var/db/repos/guru\nsync-type = git\nsync-uri = https://example.invalid/guru.git\n", encoding="utf-8")
            (hdir / "binrepos.conf").mkdir()
            (hdir / "binrepos.conf/gentoobinhost.conf").write_text("[gentoobinhost]\nsync-uri = https://mirrors.ustc.edu.cn/gentoo/releases/amd64/binpackages/23.0/x86-64-v3\n", encoding="utf-8")
            (hdir / "package.accept_keywords").mkdir()
            (hdir / "package.accept_keywords/00-overlays").write_text("# overlay\n*/*::guru ~amd64\n", encoding="utf-8")
            (hdir / "package.accept_keywords/zz-autounmask").write_text("# inbox\n", encoding="utf-8")
            (hdir / "services").write_text("sshd.service\n-bluetooth.service\n", encoding="utf-8")
            (hdir / "user-services").write_text("pipewire.service\n", encoding="utf-8")
            (hdir / "eselect").write_text("editor vi\n", encoding="utf-8")
            (hdir / "host.toml").write_text('[system]\nhostname = "legacy"\ntimezone = "UTC"\n\n[network]\nssh_port = 2222\n', encoding="utf-8")
            (hdir / "veil.pub").write_text("age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p\n", encoding="utf-8")
            (hdir / "secrets").mkdir()
            (hdir / "secrets/db.age").write_text("-----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n-----END AGE ENCRYPTED FILE-----\n", encoding="utf-8")
            (hdir / "kernel").mkdir()
            (hdir / "kernel/config").write_text("CONFIG_TEST=y\n", encoding="utf-8")

            etc_d = hdir / "etc/sub"
            etc_d.mkdir(parents=True)
            (etc_d / "inline_16l.conf").write_text("".join(f"L{i}\n" for i in range(16)), encoding="utf-8")
            (etc_d / "inline_16l.conf").chmod(0o600)
            (etc_d / "over_17l.conf").write_text("".join(f"L{i}\n" for i in range(17)), encoding="utf-8")
            (etc_d / "over_17l.conf").chmod(0o750)
            (etc_d / "exact_1k.conf").write_text("a" * 1024, encoding="utf-8")
            (etc_d / "over_1k.conf").write_text("a" * 1025, encoding="utf-8")
            (etc_d / "bin.dat").write_bytes(b"\x00\x01\x02BIN")
            (etc_d / "bad_utf8.dat").write_bytes(b"\xff\xfe\xfd")

            spec_before = system.resolve_host(ctx, "legacy")
            etc_before = {
                k.as_posix(): (system.read_etc_content(ctx, spec_before, v), system.desired_mode(v))
                for k, v in system.collect_etc_map(spec_before).items()
            }

            # 1. Smart threshold & compilation parity
            distilled = grimoire.distill_legacy_host(ctx, "legacy")
            etc_sec = distilled["etc"]
            self.assertIn("content", etc_sec["sub/inline_16l.conf"])
            self.assertEqual(etc_sec["sub/inline_16l.conf"]["mode"], "0600")
            self.assertEqual(etc_sec["sub/over_17l.conf"], {"source": "etc/sub/over_17l.conf"})
            self.assertIn("content", etc_sec["sub/exact_1k.conf"])
            self.assertEqual(etc_sec["sub/over_1k.conf"], {"source": "etc/sub/over_1k.conf"})
            self.assertEqual(etc_sec["sub/bin.dat"], {"source": "etc/sub/bin.dat"})
            self.assertEqual(etc_sec["sub/bad_utf8.dat"], {"source": "etc/sub/bad_utf8.dat"})
            self.assertEqual(distilled["system"]["timezone"], "UTC")
            self.assertEqual(distilled["network"]["ssh_port"], 2222)
            self.assertEqual(distilled["hardware"]["make_jobs"], 8)
            self.assertEqual(distilled["portage"]["emerge_jobs"], 4)
            self.assertTrue(distilled["portage"]["v3"])

            # Refuses --prune-legacy with non-default --out (exercised via `garden migrate` CLI)
            p_cli = cli.build_parser()
            ns_bad_out = cli.parse_cli_args(p_cli, ["--host", "legacy", "garden", "migrate", "--prune-legacy", "--out", str(base / "elsewhere.toml")])
            with self.assertRaises(SystemExit):
                _quiet(cli.resolve_handler(ns_bad_out.handler), ctx, ns_bad_out)

            # 2. --prune-legacy removes superseded legacy files & preserves sourced files, veil.pub, secrets/, kernel/, zz-autounmask
            ns_mig = cli.parse_cli_args(p_cli, ["--host", "legacy", "garden", "migrate", "--prune-legacy"])
            _quiet(cli.resolve_handler(ns_mig.handler), ctx, ns_mig)
            self.assertFalse(pdir.exists())
            self.assertFalse((hdir / "make.conf").exists())
            self.assertFalse((hdir / "services").exists())
            self.assertFalse((hdir / "user-services").exists())
            self.assertFalse((hdir / "eselect").exists())
            self.assertFalse((hdir / "binrepos.conf").exists())
            self.assertFalse((hdir / "repos.conf").exists())
            self.assertFalse((etc_d / "inline_16l.conf").exists())
            self.assertFalse((etc_d / "exact_1k.conf").exists())
            for keep in (
                etc_d / "over_17l.conf",
                etc_d / "over_1k.conf",
                etc_d / "bin.dat",
                etc_d / "bad_utf8.dat",
                hdir / "veil.pub",
                hdir / "secrets/db.age",
                hdir / "kernel/config",
                hdir / "package.accept_keywords/zz-autounmask",
                hdir / "host.toml",
            ):
                self.assertTrue(keep.is_file(), f"--prune-legacy deleted protected file: {keep}")
            desc_lines = desc.read_text(encoding="utf-8").splitlines()
            self.assertFalse(any("hosts/legacy " in ln for ln in desc_lines))
            self.assertTrue(any("hosts/legacy-02" in ln for ln in desc_lines))

            # 3. Post-prune unified host resolves, passes strict lint, and preserves 100% /etc byte & mode parity
            spec_after = system.resolve_host(ctx, "legacy")
            etc_after = {
                k.as_posix(): (system.read_etc_content(ctx, spec_after, v), system.desired_mode(v))
                for k, v in system.collect_etc_map(spec_after).items()
            }
            self.assertEqual(etc_after, etc_before)
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

    def test_inv_g6_mix_ops_and_draft_pure_unified_host_purity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, orig = _make_pure_unified_host(base, "uni")
            (hdir / "assets").mkdir()
            (hdir / "assets/big.conf").write_text("line\n" * 20, encoding="utf-8")
            (hdir / "assets/big.conf").chmod(0o750)
            orig["etc"]["sub/big.conf"] = {"source": "assets/big.conf"}
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(orig), encoding="utf-8")

            def _assert_pure_unified() -> dict:
                self.assertFalse((ctx.garden_root / "profiles/hosts/uni").exists(), "Must NEVER create legacy profiles/hosts/uni")
                rel_files = sorted(p.relative_to(hdir).as_posix() for p in hdir.rglob("*") if p.is_file())
                self.assertEqual(rel_files, ["assets/big.conf", "host.toml"], f"Unexpected legacy files created: {rel_files}")
                cur = grimoire.load_host_toml(hdir)
                for sec in ("system", "users", "storage", "hardware", "etc"):
                    self.assertEqual(cur[sec], orig[sec], f"Section [{sec}] was mutated/lost")
                self.assertEqual(cur["portage"]["eselect"], orig["portage"]["eselect"])
                return cur

            # 1. Direct mix_ops round-trip on pure unified host
            spec = system.resolve_host(ctx, "uni")
            _quiet(mix_ops.add_mixin, ctx, spec, "amd64", "hardening")
            spec = system.resolve_host(ctx, "uni")
            _quiet(mix_ops.add_package, ctx, spec, "amd64", "app-misc/ripgrep")
            _quiet(mix_ops.add_package, ctx, spec, "amd64", "app-misc/foo::guru")
            _quiet(mix_ops.rm_package, ctx, spec, "app-misc/mc")
            _quiet(mix_ops.pick_from_mixin, ctx, spec, "gaming", ["gui-wm/gamescope"])
            _quiet(mix_ops.set_use_flags, ctx, spec, "app-misc/jq", ["oniguruma", "-static-libs"])
            _quiet(mix_ops.set_service, ctx, spec, "enable", ["cronie"])
            _quiet(mix_ops.set_service, ctx, spec, "disable", ["bluetooth"])
            _quiet(mix_ops.set_service, ctx, spec, "enable", ["pipewire"], user=True)
            _quiet(mix_ops.add_overlay, ctx, spec, "guru", uri="https://example.invalid/guru.git", all_keywords=True)
            _quiet(mix_ops.write_host_network_config, ctx, spec, ssh_port=2200, open_tcp_ports=["80", "443"], open_udp_ports=["51820"], forward_policy="drop", explicit_forward_policy=True)
            cur = _assert_pure_unified()
            self.assertIn("hardening", cur["host"]["mixins"])
            self.assertIn("app-misc/mc", cur["portage"]["exclude"])
            self.assertIn("gui-wm/gamescope", cur["portage"]["packages"])
            self.assertEqual(cur["portage"]["keywords"]["*/*::guru"], "~amd64")
            _quiet(mix_ops.rm_overlay, ctx, spec, "guru")
            _quiet(mix_ops.rm_mixin, ctx, spec, "hardening")
            _assert_pure_unified()

            # 2. Transactional HostDraft CRUD round-trip + discard purity
            spec = system.resolve_host(ctx, "uni")
            before_tree = _snapshot_tree(ctx.garden_root)
            d_discard = draft.HostDraft.load(ctx, spec)
            d_discard.toggle_mixin("hardening")
            d_discard.add_host_package("app-misc/temp")
            self.assertEqual(_snapshot_tree(ctx.garden_root), before_tree)

            d = draft.HostDraft.load(ctx, spec)
            d.toggle_mixin("hardening")
            d.add_host_package("app-misc/neovim")
            d.add_host_package("app-misc/mc::guru")
            d.set_use_flags("media-video/mpv", "vulkan -dvd", replace=True)
            d.toggle_service("sshd.service")
            d.toggle_service("pipewire.service", user=True)
            d.set_ssh_port("2244")
            d.set_open_ports("tcp", "443, 8443")
            d.add_overlay("guru", "git", "https://example.invalid/guru.git")
            self.assertTrue(d.diff_lines())
            _quiet(d.commit, ctx, spec)
            _assert_pure_unified()

            reloaded = draft.HostDraft.load(ctx, system.resolve_host(ctx, "uni"))
            self.assertEqual(reloaded.diff_lines(), [])
            self.assertEqual(reloaded.mixins, d.mixins)
            self.assertEqual(reloaded.added, d.added)
            self.assertEqual(reloaded.excluded, d.excluded)
            self.assertEqual(reloaded.use_rules, d.use_rules)
            self.assertEqual(reloaded.services, d.services)
            self.assertEqual(reloaded.user_services, d.user_services)
            self.assertEqual(reloaded.overlays, d.overlays)
            self.assertEqual(reloaded.ssh_port, d.ssh_port)
            self.assertEqual(reloaded.open_tcp, d.open_tcp)

            # 3. CE-G5: HostDraft.set_use_flags on pure unified host MUST NOT accept a :slot atom that crashes commit()
            d_slot = draft.HostDraft.load(ctx, system.resolve_host(ctx, "uni"))
            ok_slot, _ = d_slot.set_use_flags("dev-lang/python:3.12", "sqlite")
            if ok_slot:
                try:
                    _quiet(d_slot.commit, ctx, system.resolve_host(ctx, "uni"))
                except SystemExit as exc:
                    self.fail(f"CE-G5: HostDraft.set_use_flags accepted ':slot' atom on unified host but commit() crashed with SystemExit({exc})")


def _make_convergence_sandbox(base: Path, host: str = "uni") -> dict[str, object]:
    """Shared hermetic sandbox with Portage repos, /etc, state manifests, home, and Veil out_dir."""
    ctx_base = make_host_ctx(base, "seed", split=True)
    for root, masters in ((ctx_base.framework_root, "gentoo"), (ctx_base.garden_root, "gentoo locezos")):
        (root / "metadata").mkdir(parents=True, exist_ok=True)
        (root / "metadata/layout.conf").write_text(f"masters = {masters}\n", encoding="utf-8")
    (ctx_base.framework_root / "hosts/common/repos.conf").mkdir(parents=True, exist_ok=True)
    (ctx_base.framework_root / "hosts/common/repos.conf/locezos.conf").write_text(
        "[locezos]\nlocation = /var/db/repos/locezos\n", encoding="utf-8"
    )
    hdir = ctx_base.garden_root / "hosts" / host
    hdir.mkdir(parents=True, exist_ok=True)
    etc_root = base / "etc"
    etc_root.mkdir(parents=True, exist_ok=True)
    portage_dst = base / "etc_portage"
    portage_dst.mkdir(parents=True, exist_ok=True)
    (portage_dst / "repos.conf").mkdir(exist_ok=True)
    state_dir = base / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    repo_dst = base / "repos/locezos"
    garden_dst = base / "repos/my-blooms"
    veil_out = base / "run_secrets"
    ctx = Context(
        ctx_base.framework_root,
        ctx_base.garden_root,
        portage_dst=portage_dst,
        repo_dst=repo_dst,
        etc_manifest_path=state_dir / "managed-etc.json",
    )
    return {
        "ctx": ctx,
        "hdir": hdir,
        "etc_root": etc_root,
        "portage_dst": portage_dst,
        "state_dir": state_dir,
        "portage_manifest": state_dir / "managed-portage.json",
        "services_manifest": state_dir / "managed-services.json",
        "repo_dst": repo_dst,
        "garden_dst": garden_dst,
        "veil_out": veil_out,
    }


def _apply_portage_local(ctx: Context, spec, garden_dst: Path, manifest_path: Path, *, dry_run: bool = False) -> bool:
    orig_run = system.run

    def _local_run(cmd, *, sudo=False, check=True, capture=False, stdin_text=None):
        clean = [c for c in cmd if not c.startswith("--chown=")]
        return orig_run(clean, sudo=False, check=check, capture=True, stdin_text=stdin_text)

    with (
        mock.patch.object(Context, "garden_repo_dst", new_callable=mock.PropertyMock, return_value=garden_dst),
        mock.patch.object(system, "run", side_effect=_local_run),
    ):
        return _quiet(portage.apply_portage, ctx, spec, dry_run=dry_run, manifest_path=manifest_path)


def _make_fake_visudo(base: Path) -> Path:
    fv = base / "fake-visudo"
    fv.write_text("#!/bin/sh\ngrep -qE '(^|[[:space:]])(BAD|INVALID)([[:space:]]|$)' \"$2\" && exit 1 || exit 0\n", encoding="utf-8")
    fv.chmod(0o755)
    return fv


class TestDeletionConvergenceInvariants(unittest.TestCase):
    """6 Wave-7 formal invariants (`INV-DEL1`..`INV-DEL6`) proving path-independent add-and-delete convergence."""

    def test_inv_del1_portage_manifest_ownership_keep_modified_traversal_and_profile_delete(self) -> None:
        if not shutil.which("rsync"):
            self.skipTest("rsync unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sb = _make_convergence_sandbox(base, "uni")
            ctx, hdir, pdst, gdst, mp = sb["ctx"], sb["hdir"], sb["portage_dst"], sb["garden_dst"], sb["portage_manifest"]

            # Pre-existing unmanaged & zz-autounmask files MUST NEVER be touched or pruned
            for rel, txt in (
                ("package.use/99-manual", "app-misc/manual foo\n"),
                ("package.use/zz-autounmask", "app-misc/auto bar\n"),
                ("package.accept_keywords/zz-autounmask", "app-misc/auto ~amd64\n"),
                ("repos.conf/manual.conf", "[manual]\nlocation = /var/db/repos/manual\n"),
            ):
                p = pdst / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(txt, encoding="utf-8")

            c1 = {
                "host": {"arch": "amd64", "mixins": ["base"]},
                "hardware": {"make_jobs": 4},
                "portage": {
                    "emerge_jobs": 2,
                    "binhost": "official",
                    "overlays": {"guru": "https://example.invalid/guru.git"},
                    "keywords": {"*/*::guru": "~amd64"},
                    "use": {"media-video/mpv": ["vaapi"]},
                    "mask": ["app-misc/broken"],
                },
            }
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(c1), encoding="utf-8")
            (hdir / "env").mkdir()
            (hdir / "env/no-lto.conf").write_text('CFLAGS="-O2"\n', encoding="utf-8")
            # Keep gnupg dir present so getuto doesn't interfere with idempotence
            (pdst / "gnupg").mkdir()

            _apply_portage_local(ctx, system.resolve_host(ctx, "uni"), gdst, mp, dry_run=False)
            self.assertTrue((pdst / "repos.conf/guru.conf").is_file())
            self.assertTrue((pdst / "binrepos.conf/gentoo.conf").is_file())
            self.assertTrue((pdst / "package.accept_keywords/00-overlays").is_file())
            self.assertTrue((pdst / "env/no-lto.conf").is_file())
            self.assertTrue((gdst / "profiles/hosts/uni/package.use").is_file())
            self.assertTrue((gdst / "profiles/hosts/uni/package.mask").is_file())
            with mock.patch.object(Context, "garden_repo_dst", new_callable=mock.PropertyMock, return_value=gdst):
                self.assertEqual(portage.plan_portage(ctx, system.resolve_host(ctx, "uni"), manifest_path=mp), [])

            # Hand-edit env/no-lto.conf (must trigger KEEP_MODIFIED), then drop overlays, binhost, keywords, use, mask, env/
            (pdst / "env/no-lto.conf").write_text('CFLAGS="-O3 # hand-edited"\n', encoding="utf-8")
            shutil.rmtree(hdir / "env")
            c2 = {
                "host": {"arch": "amd64", "mixins": ["base"]},
                "hardware": {"make_jobs": 4},
                "portage": {"emerge_jobs": 2, "binhost": "none"},
            }
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(c2), encoding="utf-8")

            with mock.patch.object(Context, "garden_repo_dst", new_callable=mock.PropertyMock, return_value=gdst):
                plan = portage.plan_portage(ctx, system.resolve_host(ctx, "uni"), manifest_path=mp)
            self.assertTrue(any("[PRUNE]" in d and "guru.conf" in d for d in plan))
            self.assertTrue(any("[PRUNE]" in d and "binrepos.conf/gentoo.conf" in d for d in plan))
            self.assertTrue(any("[PRUNE]" in d and "00-overlays" in d for d in plan))
            self.assertTrue(any("[KEEP_MODIFIED]" in d and "no-lto.conf" in d for d in plan))

            # dry-run mutates neither disk nor manifest
            before_pdst, before_mp = _snapshot_tree(pdst), mp.read_bytes()
            _apply_portage_local(ctx, system.resolve_host(ctx, "uni"), gdst, mp, dry_run=True)
            self.assertEqual(_snapshot_tree(pdst), before_pdst)
            self.assertEqual(mp.read_bytes(), before_mp)

            # Real apply prunes untouched orphans + empty binrepos.conf/ + profile package.use/mask via --delete
            _apply_portage_local(ctx, system.resolve_host(ctx, "uni"), gdst, mp, dry_run=False)
            self.assertFalse((pdst / "repos.conf/guru.conf").exists())
            self.assertFalse((pdst / "binrepos.conf/gentoo.conf").exists())
            self.assertFalse((pdst / "binrepos.conf").exists(), "empty managed subdir binrepos.conf/ must be removed")
            self.assertFalse((pdst / "package.accept_keywords/00-overlays").exists())
            self.assertFalse((gdst / "profiles/hosts/uni/package.use").exists(), "compiled profile --delete must remove dropped package.use")
            self.assertFalse((gdst / "profiles/hosts/uni/package.mask").exists(), "compiled profile --delete must remove dropped package.mask")
            # Hand-edited, zz-autounmask, and unmanaged files survive intact
            self.assertEqual((pdst / "env/no-lto.conf").read_text(encoding="utf-8"), 'CFLAGS="-O3 # hand-edited"\n')
            self.assertEqual((pdst / "package.use/99-manual").read_text(encoding="utf-8"), "app-misc/manual foo\n")
            self.assertEqual((pdst / "package.use/zz-autounmask").read_text(encoding="utf-8"), "app-misc/auto bar\n")
            self.assertEqual((pdst / "package.accept_keywords/zz-autounmask").read_text(encoding="utf-8"), "app-misc/auto ~amd64\n")
            self.assertEqual((pdst / "repos.conf/manual.conf").read_text(encoding="utf-8"), "[manual]\nlocation = /var/db/repos/manual\n")

            # Manifest traversal, symlink escape, zz-autounmask protection & corrupt JSON safety
            outside = base / "outside"
            outside.mkdir()
            victim = outside / "victim.conf"
            victim.write_text("KEEP\n", encoding="utf-8")
            (pdst / "symdir").symlink_to(outside)
            (pdst / "link_to_victim").symlink_to(victim)
            vsha = portage._sha256_bytes(b"KEEP\n")
            mc_sha = portage._sha256_bytes((pdst / "make.conf").read_bytes())
            adv_mp = base / "adv-portage.json"
            portage.save_portage_manifest(
                adv_mp,
                {
                    "../outside/victim.conf": vsha,
                    str(victim): vsha,
                    "symdir/victim.conf": vsha,
                    "link_to_victim": vsha,
                    "package.accept_keywords/zz-autounmask": portage._sha256_bytes(b"app-misc/auto ~amd64\n"),
                    "package.use/zz-autounmask": portage._sha256_bytes(b"app-misc/auto bar\n"),
                    "make.profile": "symlink:foo",
                    "gnupg/pubring.kbx": vsha,
                    # CE-DEL2: non-canonical relative paths for still-declared files MUST NOT emit PRUNE
                    "./make.conf": mc_sha,
                    "repos.conf//locezos.conf": portage._sha256_bytes((pdst / "repos.conf/locezos.conf").read_bytes()),
                },
                sudo=False,
            )
            with mock.patch.object(Context, "garden_repo_dst", new_callable=mock.PropertyMock, return_value=gdst):
                adv_plan = portage.plan_portage(ctx, system.resolve_host(ctx, "uni"), manifest_path=adv_mp)
            with self.subTest("CE-DEL2-portage-non-canonical-manifest"):
                adv_prunes = [d for d in adv_plan if "[PRUNE]" in d]
                self.assertEqual(adv_prunes, [], f"CE-DEL2/traversal: adversarial portage manifest emitted unsafe PRUNEs: {adv_prunes}")

            for raw_corrupt in ("{broken", "[]", "null", '{"files": "make.conf"}', '{"files": ["make.conf"]}'):
                adv_mp.write_text(raw_corrupt, encoding="utf-8")
                self.assertEqual(portage.load_portage_manifest(adv_mp), {})

            # CE-DEL3: apply_portage on an already-in-bloom host without managed-portage.json MUST bootstrap the manifest
            with self.subTest("CE-DEL3-portage-manifest-bootstrap"):
                (pdst / "env/no-lto.conf").unlink()
                (pdst / "env").rmdir()
                (pdst / "symdir").unlink()
                (pdst / "link_to_victim").unlink()
                mp.unlink()
                _apply_portage_local(ctx, system.resolve_host(ctx, "uni"), gdst, mp, dry_run=False)
                self.assertTrue(
                    mp.is_file(),
                    "CE-DEL3: apply_portage must bootstrap managed-portage.json on an already-in-bloom host so future deletions prune",
                )

    def test_inv_del2_realm_etc_unified_manifest_visudo_prune_hooks_and_authkeys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sb = _make_convergence_sandbox(base, "uni")
            ctx, hdir, etc_root = sb["ctx"], sb["hdir"], sb["etc_root"]
            fake_visudo = _make_fake_visudo(base)

            k_manual = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIManualKey manual@box"
            k_decl = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDeclaredKey decl@box"
            c1 = {
                "host": {"arch": "amd64", "mixins": ["base"]},
                "system": {"hostname": "uni", "keymap": "us", "locale": "en_US.UTF-8"},
                "users": {"alice": {"groups": ["wheel"], "shell": "/bin/sh", "sudo": "wheel", "ssh_keys": [k_decl]}},
                "etc": {
                    "motd": {"content": "hello\n", "mode": "0644"},
                    "sysctl.d/99-custom.conf": {"content": "vm.swappiness = 10\n"},
                    "systemd/system/foo.service.d/override.conf": {"content": "[Service]\nNice=5\n"},
                },
            }
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(c1), encoding="utf-8")
            spec1 = system.resolve_host(ctx, "uni")

            # 1. realm.plan_realm emits ZERO out-of-band 'etc' writes (all unified under managed-etc.json)
            home_a = base / "home/alice"
            (home_a / ".ssh").mkdir(parents=True)
            (home_a / ".ssh/authorized_keys").write_text(f"{k_manual}\n", encoding="utf-8")
            realm_acts = realm.plan_realm(
                ctx, spec1, etc_root=etc_root, passwd_entries={"alice": {"home": str(home_a), "shell": "/bin/sh", "groups": ["wheel"]}}
            )
            self.assertFalse(any(a["kind"] == "etc" for a in realm_acts))

            # 2. Apply under umask 0000: sudoers.d/90-locezos-alice must pass visudo -cf and land at exact 0440
            orig_which = shutil.which
            with mock.patch.object(shutil, "which", side_effect=lambda b: str(fake_visudo) if b == "visudo" else orig_which(b)):
                old_um = os.umask(0o000)
                try:
                    _quiet(layers._reconcile_etc, ctx, spec1, dry_run=False, etc_root=etc_root, run_hooks=False)
                finally:
                    os.umask(old_um)
            sf = etc_root / "sudoers.d/90-locezos-alice"
            self.assertTrue(sf.is_file())
            self.assertEqual(stat.S_IMODE(sf.stat().st_mode), 0o440)
            self.assertEqual(stat.S_IMODE(ctx.etc_manifest_path.stat().st_mode), 0o644)
            self.assertIn("sudoers.d/90-locezos-alice", layers.load_etc_manifest(ctx.etc_manifest_path))

            # Real visudo pre-flight check when installed on the host
            if real_visudo := orig_which("visudo") or next((p for p in ("/usr/sbin/visudo", "/sbin/visudo") if Path(p).is_file()), None):
                _ = real_visudo
                layers._install_bytes(base / "visudo_ok", b"alice ALL=(ALL:ALL) ALL\n", 0o440, sudo=False, validate_sudoers=True)
                self.assertEqual(stat.S_IMODE((base / "visudo_ok").stat().st_mode), 0o440)
                with self.assertRaises(ValueError):
                    layers._install_bytes(base / "visudo_bad", b"SYNTAX @@@ ERROR\n", 0o440, sudo=False, validate_sudoers=True)
                self.assertFalse((base / "visudo_bad").exists())

            # Missing visudo -> RuntimeError; invalid syntax in [etc."sudoers.d/90-bad"] -> ValueError, zero write
            c_bad = {**c1, "etc": {**c1["etc"], "sudoers.d/90-bad": {"content": "BAD SUDOERS\n", "mode": "0440"}}}
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(c_bad), encoding="utf-8")
            with mock.patch.object(shutil, "which", return_value=None), mock.patch.object(Path, "is_file", return_value=False):
                with self.assertRaises(RuntimeError):
                    layers._install_bytes(etc_root / "sudoers.d/90-bad", b"alice ALL=(ALL) ALL\n", 0o440, sudo=False, validate_sudoers=True)
            with mock.patch.object(shutil, "which", side_effect=lambda b: str(fake_visudo) if b == "visudo" else orig_which(b)):
                with self.assertRaises(ValueError):
                    _quiet(layers._reconcile_etc, ctx, system.resolve_host(ctx, "uni"), dry_run=False, etc_root=etc_root, run_hooks=False)
            self.assertFalse((etc_root / "sudoers.d/90-bad").exists())

            # 3. Revoke sudo, remove keymap + sysctl.d + systemd drop-in -> PRUNE deletes & fires PRUNE reload hooks
            c2 = {
                "host": {"arch": "amd64", "mixins": ["base"]},
                "system": {"hostname": "uni", "locale": "en_US.UTF-8"},
                "users": {"alice": {"groups": ["wheel"], "shell": "/bin/sh", "sudo": "none"}},
                "etc": {"motd": {"content": "hello\n", "mode": "0644"}},
            }
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(c2), encoding="utf-8")
            spec2 = system.resolve_host(ctx, "uni")
            plan2 = layers.plan_etc(ctx, spec2, etc_root=etc_root)
            pruned_rels = {c.dst.relative_to(etc_root).as_posix() for c in plan2 if c.action == "PRUNE"}
            self.assertEqual(
                pruned_rels,
                {"sudoers.d/90-locezos-alice", "vconsole.conf", "sysctl.d/99-custom.conf", "systemd/system/foo.service.d/override.conf"},
            )
            fired_hooks: list[str] = []
            with mock.patch.object(layers, "run_etc_hooks", side_effect=lambda hs: fired_hooks.extend(h.name for h in hs)):
                _quiet(layers._reconcile_etc, ctx, spec2, dry_run=False, etc_root=etc_root, run_hooks=True)
            for rel in pruned_rels:
                self.assertFalse((etc_root / rel).exists(), f"{rel} should have been pruned")
                self.assertNotIn(rel, layers.load_etc_manifest(ctx.etc_manifest_path))
            self.assertIn("sysctl", fired_hooks)
            self.assertIn("systemd-reload", fired_hooks)

            # Pruning nftables.conf must NOT fire the nftables validation hook against a deleted file
            nft_prune = [layers.EtcChange("PRUNE", etc_root / "nftables.conf", None, 0)]
            self.assertEqual(layers.plan_etc_hooks(layers.etc_changed_rels(nft_prune, etc_root)), [])

            # 4. authorized_keys managed-block strip when ssh_keys is removed from [users.alice]
            ak_with_managed = realm.merge_authorized_keys(f"{k_manual}\n", [k_decl])
            (home_a / ".ssh/authorized_keys").write_text(ak_with_managed, encoding="utf-8")
            (home_a / ".ssh").chmod(0o700)
            (home_a / ".ssh/authorized_keys").chmod(0o600)
            acts2 = realm.plan_realm(
                ctx, spec2, etc_root=etc_root, passwd_entries={"alice": {"home": str(home_a), "shell": "/bin/sh", "groups": ["wheel"]}}
            )
            ssh_acts = [a for a in acts2 if a["kind"] == "ssh_keys"]
            self.assertEqual(len(ssh_acts), 1)
            stripped = bytes(ssh_acts[0]["content"]).decode("utf-8")  # type: ignore[arg-type]
            self.assertIn(k_manual, stripped)
            self.assertNotIn(k_decl, stripped)
            self.assertNotIn(realm.AUTH_KEYS_BEGIN, stripped)

            # 5. CE-DEL2: non-canonical path "./motd" in managed-etc.json MUST NOT prune still-declared /etc/motd
            with self.subTest("CE-DEL2-etc-non-canonical-manifest"):
                layers.save_etc_manifest(ctx.etc_manifest_path, {"./motd": layers._sha256_bytes(b"hello\n")}, sudo=False)
                adv_etc = layers.plan_etc(ctx, spec2, etc_root=etc_root)
                self.assertFalse(
                    any(c.action == "PRUNE" and c.dst == etc_root / "motd" for c in adv_etc),
                    f"CE-DEL2: non-canonical './motd' in managed-etc.json pruned still-declared /etc/motd: {adv_etc}",
                )

            # 6. CE-DEL4: _reconcile_etc manifest merge must refresh unchanged declared file hashes (not overwrite with stale manifest)
            with self.subTest("CE-DEL4-etc-manifest-merge-order"):
                c_m1 = {
                    "host": {"arch": "amd64", "mixins": ["base"]},
                    "etc": {"a.conf": {"content": "v1\n"}, "b.conf": {"content": "x\n"}},
                }
                (hdir / "host.toml").write_text(grimoire.dump_host_toml(c_m1), encoding="utf-8")
                _quiet(layers._reconcile_etc, ctx, system.resolve_host(ctx, "uni"), dry_run=False, etc_root=etc_root, run_hooks=False)
                # Disk a.conf already updated to v2 while C2 sets a.conf=v2 and drops b.conf
                (etc_root / "a.conf").write_text("v2\n", encoding="utf-8")
                c_m2 = {"host": {"arch": "amd64", "mixins": ["base"]}, "etc": {"a.conf": {"content": "v2\n"}}}
                (hdir / "host.toml").write_text(grimoire.dump_host_toml(c_m2), encoding="utf-8")
                _quiet(layers._reconcile_etc, ctx, system.resolve_host(ctx, "uni"), dry_run=False, etc_root=etc_root, run_hooks=False)
                self.assertEqual(
                    layers.load_etc_manifest(ctx.etc_manifest_path).get("a.conf"),
                    layers._sha256_bytes(b"v2\n"),
                    "CE-DEL4: _reconcile_etc overwrote current declared hash with stale manifest entry",
                )

    def test_inv_del3_services_orphan_disable_remote_safety_prepersist_retry_and_corrupt_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sb = _make_convergence_sandbox(base, "uni")
            ctx, hdir, sm = sb["ctx"], sb["hdir"], sb["services_manifest"]

            # 1. All 6 REMOTE_TRANSPORT_UNITS (bare & .service) + explicit disable + orphan disable NEVER receive --now
            all_transports = (
                "sshd", "sshd.service",
                "ssh", "ssh.service",
                "tailscaled", "tailscaled.service",
                "tsshd", "tsshd.service",
                "systemd-networkd", "systemd-networkd.service",
                "NetworkManager", "NetworkManager.service",
            )
            (hdir / "host.toml").write_text(
                grimoire.dump_host_toml({
                    "host": {"arch": "amd64", "mixins": ["base"]},
                    "services": {"enable": ["newsvc.service"], "disable": ["expdis.service"]},
                }),
                encoding="utf-8",
            )
            # Pre-populate manifest with all 6 remote transports + 1 normal orphan + 1 failing orphan (unmanaged cronie.service NOT in manifest)
            layers.save_services_manifest(
                sm,
                {
                    "system": [
                        "sshd.service", "ssh.service", "tailscaled.service",
                        "tsshd.service", "systemd-networkd.service", "NetworkManager.service",
                        "docker.service", "flaky.service",
                    ],
                    "user": [],
                },
                sudo=False,
            )

            def _fake_query(units, *, user=False):
                out = {}
                for u in units:
                    if u == "newsvc.service":
                        out[u] = ("disabled", False, False)
                    else:
                        out[u] = ("enabled", True, False)
                return out

            recorded_cmds: list[list[str]] = []
            manifest_at_orphan_now: list[dict] = []

            def _fake_run(cmd, *, sudo=False, check=True, capture=False, stdin_text=None):
                recorded_cmds.append(list(cmd))
                if "disable" in cmd and "--now" in cmd and cmd[-1] in ("docker.service", "flaky.service"):
                    # Manifest MUST ALREADY be persisted without the orphan BEFORE disable --now executes
                    manifest_at_orphan_now.append(layers.load_services_manifest(sm))
                rc = 1 if cmd[-1] == "flaky.service" else 0
                return subprocess.CompletedProcess(cmd, rc, stdout="", stderr="failed" if rc else "")

            buf = io.StringIO()
            with (
                mock.patch.object(layers, "batch_systemd_query", side_effect=_fake_query),
                mock.patch.object(system, "run", side_effect=_fake_run),
                redirect_stdout(buf),
            ):
                changed = layers._reconcile_services(ctx, system.resolve_host(ctx, "uni"), dry_run=False, manifest_path=sm)

            self.assertTrue(changed)
            # Unmanaged cronie.service is never queried or disabled
            self.assertFalse(any("cronie.service" in c for c in recorded_cmds))
            # Ordering: enable & explicit disable execute STRICTLY BEFORE any orphan disable
            en_idx = next(i for i, c in enumerate(recorded_cmds) if "enable" in c and "newsvc.service" in c)
            exp_idx = next(i for i, c in enumerate(recorded_cmds) if "disable" in c and "expdis.service" in c)
            orph_indices = [i for i, c in enumerate(recorded_cmds) if "disable" in c and c[-1] in ("sshd.service", "docker.service", "flaky.service")]
            self.assertTrue(orph_indices and en_idx < min(orph_indices) and exp_idx < min(orph_indices))
            # Pre-persist check: managed-services.json ALREADY dropped docker.service & flaky.service before disable --now ran
            self.assertTrue(manifest_at_orphan_now)
            for snap in manifest_at_orphan_now:
                self.assertEqual(snap["system"], ["newsvc.service"])
            # Retry check: flaky.service failed (rc=1) -> re-added to manifest for retry; docker.service succeeded -> stays removed
            after_retry = layers.load_services_manifest(sm)
            self.assertEqual(after_retry["system"], ["flaky.service", "newsvc.service"])
            # Remote transport safety: NONE of the 6 remote transport units received --now, and safety notice emitted
            for u in ("sshd.service", "ssh.service", "tailscaled.service", "tsshd.service", "systemd-networkd.service", "NetworkManager.service"):
                u_cmds = [c for c in recorded_cmds if "disable" in c and u in c]
                self.assertTrue(u_cmds, f"expected disable command for orphan {u}")
                for c in u_cmds:
                    self.assertNotIn("--now", c, f"REMOTE_TRANSPORT_UNITS violation: '--now' passed to {c}")
            self.assertIn("kept active to avoid cutting remote session", buf.getvalue())
            # Also verify bare names normalize to REMOTE_TRANSPORT_UNITS
            for bare in all_transports:
                self.assertIn(layers._norm_unit(bare), layers.REMOTE_TRANSPORT_UNITS)

            # 2. CE-DEL1a/b/c: corrupt / malformed / unnormalized managed-services.json safety
            for bad_raw in (
                "{broken",
                "[]",
                "null",
                json.dumps({"system": None, "user": 123}),
                json.dumps({"system": "sshd.service", "user": []}),
                json.dumps({"system": {"--help": True}, "user": []}),
                json.dumps({"system": ["-evil", "--help", "../bad", "bad unit"], "user": []}),
            ):
                with self.subTest("CE-DEL1-corrupt-manifest", raw=bad_raw):
                    sm.write_text(bad_raw, encoding="utf-8")
                    loaded = layers.load_services_manifest(sm)
                    self.assertEqual(
                        loaded,
                        {"system": [], "user": []},
                        f"CE-DEL1: corrupt managed-services.json {bad_raw!r} must yield empty manifest, got {loaded!r}",
                    )

            # Unstripped whitespace in manifest must normalize cleanly (not bypass REMOTE_TRANSPORT_UNITS)
            with self.subTest("CE-DEL1-whitespace-transport"):
                sm.write_text(json.dumps({"system": [" sshd.service "], "user": []}), encoding="utf-8")
                self.assertEqual(
                    layers.load_services_manifest(sm),
                    {"system": ["sshd.service"], "user": []},
                    "CE-DEL1: whitespace-padded unit in managed-services.json must be stripped/normalized",
                )

            # CE-DEL1d: bare "sshd" in managed-services.json when host declares "sshd" enabled MUST NOT create false ORPHAN
            with self.subTest("CE-DEL1-bare-unit-false-orphan"):
                (hdir / "host.toml").write_text(
                    grimoire.dump_host_toml({"host": {"arch": "amd64", "mixins": ["base"]}, "services": {"enable": ["sshd"]}}),
                    encoding="utf-8",
                )
                sm.write_text(json.dumps({"system": ["sshd"], "user": []}), encoding="utf-8")
                with mock.patch.object(layers, "batch_systemd_query", side_effect=lambda us, *, user=False: {u: ("enabled", True, False) for u in us}):
                    rows_bare = layers.inspect_services(system.resolve_host(ctx, "uni"), ctx=ctx, manifest_path=sm)
                self.assertFalse(
                    any(r.state == "ORPHAN" for r in rows_bare),
                    f"CE-DEL1: bare 'sshd' in managed-services.json caused false ORPHAN when sshd is enabled: {rows_bare}",
                )

            # CE-DEL1e: template/socket/case variants of remote transport units MUST NOT receive --now
            with self.subTest("CE-DEL1-transport-variants"):
                variants = ("sshd@22.service", "tsshd@user.service", "sshd.socket", "ssh.socket", "SSHD.service", "networkmanager.service")
                (hdir / "host.toml").write_text(grimoire.dump_host_toml({"host": {"arch": "amd64", "mixins": ["base"]}}), encoding="utf-8")
                layers.save_services_manifest(sm, {"system": list(variants), "user": []}, sudo=False)
                var_cmds: list[list[str]] = []
                with (
                    mock.patch.object(layers, "batch_systemd_query", side_effect=lambda us, *, user=False: {u: ("enabled", True, False) for u in us}),
                    mock.patch.object(system, "run", side_effect=lambda cmd, **kw: (var_cmds.append(list(cmd)), subprocess.CompletedProcess(cmd, 0, "", ""))[1]),
                ):
                    _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "uni"), dry_run=False, manifest_path=sm)
                for v in variants:
                    v_cmds = [c for c in var_cmds if "disable" in c and v in c]
                    for c in v_cmds:
                        self.assertNotIn("--now", c, f"CE-DEL1e: remote transport variant {v!r} must NEVER receive '--now': {c}")

    def test_inv_del4_veil_last_secret_orphan_pruning_without_age(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sb = _make_convergence_sandbox(base, "uni")
            ctx, hdir, out_dir = sb["ctx"], sb["hdir"], sb["veil_out"]
            (hdir / "host.toml").write_text(grimoire.dump_host_toml({"host": {"arch": "amd64", "mixins": ["base"]}}), encoding="utf-8")
            fake_age, key_path = _make_fake_age(base)
            (hdir / "veil.pub").write_text("age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p\n", encoding="utf-8")
            spec = system.resolve_host(ctx, "uni")
            veil.seal_secret(ctx, spec, "last_tok", plaintext=b"TOP_SECRET", age_bin=str(fake_age))
            self.assertTrue(veil.reveal_secrets(ctx, spec, out_dir=out_dir, age_bin=str(fake_age), key_path=key_path))
            self.assertTrue((out_dir / "last_tok").is_file())

            # 1. Delete last .age file (secrets/ dir exists & empty), remove age binary + key -> dry_run preserves, real bloom prunes
            (hdir / "secrets/last_tok.age").unlink()
            key_path.unlink()
            with mock.patch.object(shutil, "which", return_value=None):
                _quiet(layers._reconcile_veil, ctx, spec, dry_run=True, explicit=False, out_dir=out_dir)
                self.assertTrue((out_dir / "last_tok").is_file(), "dry_run must not delete orphan secret")
                self.assertTrue(_quiet(layers._reconcile_veil, ctx, spec, dry_run=False, explicit=False, out_dir=out_dir))
            self.assertFalse((out_dir / "last_tok").exists())

            # 2. Remove secrets/ directory completely (absent secrets/), with live file + live symlink orphan -> prunes safely without touching symlink target
            (hdir / "secrets").rmdir()
            victim = base / "victim.txt"
            victim.write_text("KEEP\n", encoding="utf-8")
            (out_dir / "orphan_file").write_text("STALE", encoding="utf-8")
            (out_dir / "orphan_file").chmod(0o400)
            (out_dir / "orphan_link").symlink_to(victim)
            with mock.patch.object(shutil, "which", return_value=None):
                self.assertTrue(_quiet(layers._reconcile_veil, ctx, spec, dry_run=False, explicit=True, out_dir=out_dir))
            self.assertFalse((out_dir / "orphan_file").exists())
            self.assertFalse((out_dir / "orphan_link").is_symlink())
            self.assertEqual(victim.read_text(encoding="utf-8"), "KEEP\n")

    def test_inv_del5_full_path_independence_across_all_layers(self) -> None:
        if not shutil.which("rsync"):
            self.skipTest("rsync unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_visudo = _make_fake_visudo(base)
            fake_age, key_path = _make_fake_age(base)
            k_manual = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIManualUnchanged manual@box"
            k_c1 = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIC1OnlyKey c1@box"

            c1 = {
                "host": {"arch": "amd64", "mixins": ["base", "tools"]},
                "hardware": {"make_jobs": 4},
                "portage": {
                    "emerge_jobs": 2,
                    "binhost": "official",
                    "overlays": {"guru": "https://example.invalid/guru.git"},
                    "keywords": {"*/*::guru": "~amd64"},
                    "use": {"media-video/mpv": ["vaapi"]},
                    "mask": ["app-misc/broken"],
                },
                "services": {"enable": ["docker.service", "sshd.service"]},
                "system": {"hostname": "uni", "keymap": "us", "locale": "en_US.UTF-8"},
                "users": {"alice": {"groups": ["wheel"], "shell": "/bin/sh", "sudo": "wheel", "ssh_keys": [k_c1]}},
                "storage": {"trim": True},
                "etc": {"motd": {"content": "C1\n"}, "sysctl.d/99-c1.conf": {"content": "vm.swappiness = 10\n"}},
            }
            c2 = {
                "host": {"arch": "amd64", "mixins": ["base"]},
                "hardware": {"make_jobs": 4},
                "portage": {"emerge_jobs": 2, "binhost": "none"},
                "services": {"enable": ["sshd.service"]},
                "system": {"hostname": "uni", "locale": "en_US.UTF-8"},
                "users": {"alice": {"groups": ["wheel"], "shell": "/bin/sh", "sudo": "none"}},
                "storage": {"trim": False},
                "etc": {"motd": {"content": "C2\n"}},
            }

            def _init_S(sub: str) -> tuple[dict[str, object], dict[str, tuple[str, bool, bool]], Path]:
                sb = _make_convergence_sandbox(base / sub, "uni")
                pdst, etc_root = sb["portage_dst"], sb["etc_root"]
                (pdst / "gnupg").mkdir()
                (pdst / "package.use").mkdir()
                (pdst / "package.use/99-manual").write_text("app-misc/manual foo\n", encoding="utf-8")
                (pdst / "package.accept_keywords").mkdir()
                (pdst / "package.accept_keywords/zz-autounmask").write_text("app-misc/auto ~amd64\n", encoding="utf-8")
                (etc_root / "manual.conf").write_text("UNMANAGED_ETC\n", encoding="utf-8")
                home_a = base / sub / "home/alice"
                (home_a / ".ssh").mkdir(parents=True)
                (home_a / ".ssh").chmod(0o700)
                (home_a / ".ssh/authorized_keys").write_text(f"{k_manual}\n", encoding="utf-8")
                (home_a / ".ssh/authorized_keys").chmod(0o600)
                # Simulated systemd DB: cronie.service is an unmanaged OS unit; fstrim/docker/sshd start disabled
                svc_db = {
                    "cronie.service": ("enabled", True, False),
                    "fstrim.timer": ("disabled", False, False),
                    "docker.service": ("disabled", False, False),
                    "sshd.service": ("disabled", False, False),
                }
                return sb, svc_db, home_a

            def _bloom_all(sb: dict[str, object], svc_db: dict[str, tuple[str, bool, bool]], home_a: Path, cfg: dict, *, with_secret: bool) -> None:
                ctx, hdir, etc_root, gdst = sb["ctx"], sb["hdir"], sb["etc_root"], sb["garden_dst"]
                mp, sm, vout = sb["portage_manifest"], sb["services_manifest"], sb["veil_out"]
                (hdir / "host.toml").write_text(grimoire.dump_host_toml(cfg), encoding="utf-8")
                spec = system.resolve_host(ctx, "uni")
                if with_secret:
                    (hdir / "veil.pub").write_text("age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p\n", encoding="utf-8")
                    veil.seal_secret(ctx, spec, "ephemeral", plaintext=b"S1", age_bin=str(fake_age))
                elif (hdir / "secrets").exists():
                    shutil.rmtree(hdir / "secrets")

                # 1. Portage
                _apply_portage_local(ctx, spec, gdst, mp, dry_run=False)
                # 2. /etc + realm (/etc files & sudoers + authorized_keys)
                orig_which = shutil.which
                with mock.patch.object(shutil, "which", side_effect=lambda b: str(fake_visudo) if b == "visudo" else orig_which(b)):
                    _quiet(layers._reconcile_etc, ctx, spec, dry_run=False, etc_root=etc_root, run_hooks=False)
                acts = realm.plan_realm(
                    ctx, spec, etc_root=etc_root, passwd_entries={"alice": {"home": str(home_a), "shell": "/bin/sh", "groups": ["wheel"]}}
                )
                for a in acts:
                    if a["kind"] == "ssh_keys":
                        Path(str(a["dst"])).write_bytes(bytes(a["content"]))  # type: ignore[arg-type]
                        Path(str(a["dst"])).chmod(0o600)
                # 3. Services
                def _svc_run(cmd, *, sudo=False, check=True, capture=False, stdin_text=None):
                    if cmd and cmd[0] == "systemctl":
                        sep = cmd.index("--")
                        targets = cmd[sep + 1 :]
                        if "enable" in cmd:
                            for u in targets:
                                svc_db[u] = ("enabled", True, False)
                        elif "disable" in cmd:
                            stop = "--now" in cmd
                            for u in targets:
                                _, was_act, _ = svc_db.get(u, ("disabled", False, False))
                                svc_db[u] = ("disabled", False if stop else was_act, False)
                    return subprocess.CompletedProcess(cmd, 0, "", "")

                with (
                    mock.patch.object(layers, "batch_systemd_query", side_effect=lambda us, *, user=False: {u: svc_db.get(u, ("not-found", False, False)) for u in us}),
                    mock.patch.object(system, "run", side_effect=_svc_run),
                ):
                    _quiet(layers._reconcile_services, ctx, spec, dry_run=False, manifest_path=sm)
                # 4. Veil
                if with_secret:
                    veil.reveal_secrets(ctx, spec, out_dir=vout, age_bin=str(fake_age), key_path=key_path)
                else:
                    with mock.patch.object(shutil, "which", return_value=None):
                        _quiet(layers._reconcile_veil, ctx, spec, dry_run=False, explicit=False, out_dir=vout)

            # Path A: bloom(bloom(S, C1), C2)
            sb_a, svc_a, home_a = _init_S("path_a")
            _bloom_all(sb_a, svc_a, home_a, c1, with_secret=True)
            _bloom_all(sb_a, svc_a, home_a, c2, with_secret=False)

            # Path B: bloom(S, C2)
            sb_b, svc_b, home_b = _init_S("path_b")
            _bloom_all(sb_b, svc_b, home_b, c2, with_secret=False)

            # Exact path-independence across every managed & unmanaged surface
            self.assertEqual(_snapshot_tree(sb_a["portage_dst"]), _snapshot_tree(sb_b["portage_dst"]))
            self.assertEqual(_snapshot_tree(sb_a["garden_dst"]), _snapshot_tree(sb_b["garden_dst"]))
            self.assertEqual(_snapshot_tree(sb_a["etc_root"]), _snapshot_tree(sb_b["etc_root"]))
            self.assertEqual(
                portage.load_portage_manifest(sb_a["portage_manifest"]),
                portage.load_portage_manifest(sb_b["portage_manifest"]),
            )
            self.assertEqual(
                layers.load_etc_manifest(sb_a["ctx"].etc_manifest_path),
                layers.load_etc_manifest(sb_b["ctx"].etc_manifest_path),
            )
            self.assertEqual(
                layers.load_services_manifest(sb_a["services_manifest"]),
                layers.load_services_manifest(sb_b["services_manifest"]),
            )
            self.assertEqual(svc_a, svc_b)
            self.assertEqual((home_a / ".ssh/authorized_keys").read_text(encoding="utf-8"), (home_b / ".ssh/authorized_keys").read_text(encoding="utf-8"))
            self.assertFalse(veil.has_live_secrets(sb_a["veil_out"]))
            self.assertFalse(veil.has_live_secrets(sb_b["veil_out"]))

            # Unmanaged state in S survived completely untouched
            self.assertEqual((sb_a["portage_dst"] / "package.use/99-manual").read_text(encoding="utf-8"), "app-misc/manual foo\n")
            self.assertEqual((sb_a["portage_dst"] / "package.accept_keywords/zz-autounmask").read_text(encoding="utf-8"), "app-misc/auto ~amd64\n")
            self.assertEqual((sb_a["etc_root"] / "manual.conf").read_text(encoding="utf-8"), "UNMANAGED_ETC\n")
            self.assertEqual(svc_a["cronie.service"], ("enabled", True, False))
            self.assertEqual((home_a / ".ssh/authorized_keys").read_text(encoding="utf-8").strip(), k_manual)

    def test_inv_del6_zero_ghost_feature_surface(self) -> None:
        self.assertFalse((config.PACKAGE_ROOT / "chrono.py").exists(), "src/locezos/chrono.py must be deleted")
        ghost_patterns = {
            "rings": re.compile(r"\brings\b", re.I),
            "chrono": re.compile(r"\bchrono\b", re.I),
            "btrfs_snapshots": re.compile(r"btrfs_snapshots", re.I),
            "snapper": re.compile(r"\bsnapper\b", re.I),
            "garden_lock": re.compile(r"garden\s+lock", re.I),
            "locezos_lock": re.compile(r"locezos\.lock", re.I),
            "no_ring": re.compile(r"--no-ring", re.I),
            "no_lock": re.compile(r"--no-lock", re.I),
            "note_flag": re.compile(r"--note\b", re.I),
            "amber_lock": re.compile(r"amber_lock|default_lock_path|LOCK_SCHEMA_VERSION", re.I),
            "rewind": re.compile(r"\brewind\b", re.I),
            "lockfile": re.compile(r"lockfile", re.I),
        }
        hits: list[str] = []
        for root in (config.PACKAGE_ROOT, config.REPO_ROOT / "hosts/common", config.REPO_ROOT / "providers", config.REPO_ROOT / "profiles"):
            if not root.exists():
                continue
            for p in sorted(root.rglob("*")):
                if not p.is_file() or "__pycache__" in p.parts or p.suffix == ".pyc":
                    continue
                txt = p.read_text(encoding="utf-8", errors="replace")
                for kind, rx in ghost_patterns.items():
                    if m := rx.search(txt):
                        ln = txt.count("\n", 0, m.start()) + 1
                        hits.append(f"{p.relative_to(config.REPO_ROOT)}:{ln} [{kind}]")
        self.assertEqual(hits, [], f"Ghost feature references remain: {hits}")
        for argv in (["rings"], ["garden", "lock"]):
            with mock.patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    cli.main(argv)
            self.assertEqual(cm.exception.code, 2, f"Ghost CLI {argv!r} must exit 2")


class TestCordisInvariants(unittest.TestCase):
    """6 Wave-8 Cordis Spatiotemporal Microkernel invariants (`INV-CRD1`..`INV-CRD6`)."""

    def test_inv_crd1_temporal_invertibility_lifo_ledger_and_file_tree_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ledger = base / "state/effects.json"

            # 1. Exact LIFO unwind order across incremental registrations + dry_run purity
            e1 = {f"file:/etc/k{i}.conf": {"rel": f"k{i}.conf", "path": f"/etc/k{i}.conf", "sha256": f"h{i}"} for i in (1, 2)}
            ch1, orph1 = kernel.reconcile_effect_ledger(ledger, e1, dry_run=True, sudo=False)
            self.assertEqual(ch1, ["file:/etc/k1.conf", "file:/etc/k2.conf"])
            self.assertEqual(orph1, [])
            self.assertFalse(ledger.exists(), "dry_run=True must not create effects.json")

            kernel.reconcile_effect_ledger(ledger, e1, dry_run=False, sudo=False)
            e2 = {**e1, **{f"file:/etc/k{i}.conf": {"rel": f"k{i}.conf", "path": f"/etc/k{i}.conf", "sha256": f"h{i}"} for i in (3, 4)}}
            kernel.reconcile_effect_ledger(ledger, e2, dry_run=False, sudo=False)
            self.assertEqual(list(kernel.load_ledger(ledger)), [f"file:/etc/k{i}.conf" for i in (1, 2, 3, 4)])

            # Drop k2 and k4 -> orphans MUST yield [k4, k2] (exact LIFO)
            e3 = {k: v for k, v in e2.items() if k in ("file:/etc/k1.conf", "file:/etc/k3.conf")}
            _, orph3 = kernel.reconcile_effect_ledger(ledger, e3, dry_run=False, sudo=False)
            self.assertEqual(orph3, ["file:/etc/k4.conf", "file:/etc/k2.conf"])
            # Drop remaining k1 and k3 -> orphans MUST yield [k3, k1]
            _, orph4 = kernel.reconcile_effect_ledger(ledger, {}, dry_run=False, sudo=False)
            self.assertEqual(orph4, ["file:/etc/k3.conf", "file:/etc/k1.conf"])

            # 2. Corrupt / malformed / traversal / symlink effects.json never crashes or deletes live files
            victim = base / "outside_victim.conf"
            victim.write_text("KEEP\n", encoding="utf-8")
            corrupt_payloads = (
                "{broken",
                "[]",
                "null",
                json.dumps({"version": 99, "effects": {"file:/etc/a": {"sha256": "x"}}}),
                json.dumps({"version": 1, "effects": "not-a-dict"}),
                json.dumps({
                    "version": 1,
                    "order": [123, None, "file:/etc/../outside_victim.conf"],
                    "effects": {
                        "file:/etc/not_dict": "bad",
                        "file:/etc/../outside_victim.conf": {"sha256": kernel.sha256_bytes(b"KEEP\n")},
                        "file:/etc//dup": {"sha256": "abc"},
                        "file:/etc/./dot": {"sha256": "abc"},
                        "file:/etc/trailing/": {"sha256": "abc"},
                        "file:/etc/ctrl\nbad": {"sha256": "abc"},
                        "file:/etc/rel_bad": {"rel": "../outside_victim.conf", "sha256": "abc"},
                        "file:/etc/path_bad": {"path": "/etc/../outside_victim.conf", "sha256": "abc"},
                        "block:/etc/a": {"sha256": "abc"},
                        "BAD:/etc/a": {"sha256": "abc"},
                    },
                }),
            )
            for raw in corrupt_payloads:
                ledger.write_text(raw, encoding="utf-8")
                self.assertEqual(kernel.load_ledger(ledger), {}, f"corrupt ledger {raw!r} must sanitize to empty")
            # Symlinked effects.json must be ignored on load & safely replaced without touching target
            sym_ledger = base / "state/sym-effects.json"
            sym_ledger.symlink_to(victim)
            self.assertEqual(kernel.load_ledger(sym_ledger), {})
            kernel.reconcile_effect_ledger(sym_ledger, e1, dry_run=False, sudo=False)
            self.assertFalse(sym_ledger.is_symlink())
            self.assertEqual(victim.read_text(encoding="utf-8"), "KEEP\n")

            # 3. plan_file_tree canonical rels, KEEP_MODIFIED, protect_names, CONFLICT_DIR & symlink/traversal safety
            root = base / "fhs_root"
            root.mkdir()
            outside = base / "outside"
            outside.mkdir()
            ext_file = outside / "target.txt"
            ext_file.write_text("SAFE\n", encoding="utf-8")
            (root / "kept.conf").write_text("HAND_EDITED\n", encoding="utf-8")
            (root / "prune_me.conf").write_text("ORIG\n", encoding="utf-8")
            (root / "zz-autounmask").write_text("AUTO\n", encoding="utf-8")
            (root / "zz-autounmask").chmod(0o644)
            (root / "existing_dir").mkdir()
            (root / "sym_dir").symlink_to(outside)
            (root / "sym_file").symlink_to(ext_file)
            desired = {
                "good.conf": (b"OK\n", 0o644, None, None),
                "zz-autounmask": (b"AUTO\n", 0o644, None, None),
                "existing_dir": (b"NO\n", 0o644, None, None),
                "./noncanon.conf": (b"NO\n", 0o644, None, None),
                "a//b.conf": (b"NO\n", 0o644, None, None),
                "../escape.conf": (b"NO\n", 0o644, None, None),
                "sym_dir/target.txt": (b"NO\n", 0o644, None, None),
            }
            tracked = {
                "kept.conf": kernel.sha256_bytes(b"ORIG\n"),
                "prune_me.conf": kernel.sha256_bytes(b"ORIG\n"),
                "zz-autounmask": kernel.sha256_bytes(b"AUTO\n"),
                "./good.conf": kernel.sha256_bytes(b"OK\n"),
                "../outside/target.txt": kernel.sha256_bytes(b"SAFE\n"),
                "sym_dir/target.txt": kernel.sha256_bytes(b"SAFE\n"),
                "sym_file": kernel.sha256_bytes(b"SAFE\n"),
            }
            ops, next_tracked = kernel.plan_file_tree(root, desired, tracked, protect_names=frozenset({"zz-autounmask"}))
            by_rel = {op.rel: op.action for op in ops}
            self.assertEqual(by_rel, {"existing_dir": "CONFLICT_DIR", "good.conf": "NEW", "kept.conf": "KEEP_MODIFIED", "prune_me.conf": "PRUNE"})
            self.assertIn("good.conf", next_tracked)
            self.assertIn("kept.conf", next_tracked)
            self.assertNotIn("zz-autounmask", next_tracked)
            self.assertNotIn("prune_me.conf", next_tracked)
            self.assertNotIn("existing_dir", next_tracked)

            # 4. CE-CRD1: install_file_bytes(sudo=True) onto a symlink-to-directory MUST NOT drop a file inside the target dir
            if shutil.which("install"):
                with self.subTest("CE-CRD1-install-symlink-to-dir"):
                    esc_dir = base / "esc_dir"
                    esc_dir.mkdir()
                    sym_to_dir = root / "link_to_dir.conf"
                    sym_to_dir.symlink_to(esc_dir)
                    orig_run = system.run

                    def _unpriv_install(cmd, *, sudo=False, check=True, capture=False, stdin_text=None):
                        cleaned = []
                        it = iter(cmd)
                        for tok in it:
                            if tok in ("-o", "-g"):
                                next(it, None)
                            else:
                                cleaned.append(tok)
                        return orig_run(cleaned, sudo=False, check=check, capture=True, stdin_text=stdin_text)

                    with mock.patch.object(system, "run", side_effect=_unpriv_install):
                        kernel.install_file_bytes(sym_to_dir, b"REPLACED\n", 0o644, sudo=True)
                    self.assertEqual(
                        list(esc_dir.iterdir()),
                        [],
                        f"CE-CRD1: install_file_bytes followed symlink-to-dir and wrote into target dir: {list(esc_dir.iterdir())}",
                    )
                    self.assertFalse(sym_to_dir.is_symlink(), "CE-CRD1: symlink-to-dir was not replaced")
                    self.assertEqual(sym_to_dir.read_bytes(), b"REPLACED\n")

            # 5. CE-CRD1b: install_file_bytes(sudo=False) under umask 0000 MUST NOT create world-writable 0o777 parent dirs
            with self.subTest("CE-CRD1b-umask-0000-parent-dir-mode"):
                old_um = os.umask(0o000)
                try:
                    deep_dst = root / "nested_a/nested_b/secret.conf"
                    kernel.install_file_bytes(deep_dst, b"k=v\n", 0o600, sudo=False)
                finally:
                    os.umask(old_um)
                self.assertEqual(stat.S_IMODE(deep_dst.stat().st_mode), 0o600)
                for pdir in (deep_dst.parent, deep_dst.parent.parent):
                    self.assertEqual(
                        stat.S_IMODE(pdir.stat().st_mode) & 0o022,
                        0,
                        f"CE-CRD1b: newly created dir {pdir} widened to {oct(stat.S_IMODE(pdir.stat().st_mode))} under umask 0000",
                    )

    def test_inv_crd2_spatial_coeffect_activation_permutation_and_cycle_rejection(self) -> None:
        # 1. Exhaustive permutation invariance across all 5! = 120 registration orders + cascade deactivation + optional degradation
        def _make_specs() -> list[kernel.FiberSpec]:
            def _s_fhs(sc: kernel.FiberScope) -> None:
                sc.provide("fhs", "FHS_SVC")
                sc.emit(kernel.FileEffect(Path("/etc/base.conf"), Path("/etc"), "base.conf", b"1\n", 0o644, sc.name))

            def _s_fw(sc: kernel.FiberScope) -> None:
                sc.provide("firewall", [])

            def _s_ts(sc: kernel.FiberScope) -> None:
                assert sc.service("fhs") == "FHS_SVC"
                if (fw := sc.service("firewall")) is not None:
                    fw.append("udp/41641")
                assert sc.service("vpn") is None
                sc.emit(kernel.UnitEffect("tailscaled.service", "system", "enable", sc.name))

            def _s_vpn(sc: kernel.FiberScope) -> None:
                sc.provide("vpn", "VPN_SVC")

            def _s_vpn_user(sc: kernel.FiberScope) -> None:
                sc.emit(kernel.UnitEffect("vpn-client.service", "system", "enable", sc.name))

            return [
                kernel.FiberSpec("provider:fhs", provides=("fhs",), setup=_s_fhs),
                kernel.FiberSpec("provider:firewall", provides=("firewall",), setup=_s_fw),
                kernel.FiberSpec("mixin:tailscale", inject=("fhs",), optional=("firewall", "vpn"), setup=_s_ts),
                kernel.FiberSpec("provider:vpn", provides=("vpn",), inject=("missing_cap",), setup=_s_vpn),
                kernel.FiberSpec("consumer:vpn", inject=("vpn",), setup=_s_vpn_user),
            ]

        baseline = None
        for perm in itertools.permutations(_make_specs()):
            fc = kernel.FiberContext()
            for sp in perm:
                fc.register(sp)
            act = fc.resolve()
            snap = (act, fc.inactive_fibers(), fc.effects(), fc.service("firewall"), fc.service("vpn"))
            if baseline is None:
                baseline = snap
            else:
                self.assertEqual(snap, baseline)
        assert baseline is not None
        self.assertEqual(baseline[0], ("provider:fhs", "provider:firewall", "mixin:tailscale"))
        self.assertEqual(baseline[1], {"provider:vpn": ("missing_cap",), "consumer:vpn": ("vpn",)})
        self.assertEqual(baseline[3], ["udp/41641"])
        self.assertIsNone(baseline[4])

        # 2. Cycle rejection (self, 2-cycle, 3-cycle, optional-cycle) + duplicate provider/fiber + undeclared service
        cycle_cases = (
            [kernel.FiberSpec("a", provides=("x",), inject=("x",))],
            [kernel.FiberSpec("a", provides=("x",), optional=("x",))],
            [kernel.FiberSpec("a", provides=("x",), inject=("y",)), kernel.FiberSpec("b", provides=("y",), inject=("x",))],
            [
                kernel.FiberSpec("a", provides=("x",), inject=("z",)),
                kernel.FiberSpec("b", provides=("y",), inject=("x",)),
                kernel.FiberSpec("c", provides=("z",), inject=("y",)),
            ],
            [kernel.FiberSpec("a", provides=("x",), optional=("y",)), kernel.FiberSpec("b", provides=("y",), inject=("x",))],
        )
        for specs in cycle_cases:
            fc = kernel.FiberContext()
            for sp in specs:
                fc.register(sp)
            with self.assertRaises(ValueError, msg=f"cyclic fiber graph must raise ValueError: {[s.name for s in specs]}"):
                fc.resolve()

        fc_dup = kernel.FiberContext()
        fc_dup.register(kernel.FiberSpec("a", provides=("x",)))
        fc_dup.register(kernel.FiberSpec("b", provides=("x",)))
        with self.assertRaises(ValueError):
            fc_dup.resolve()

        fc_undec = kernel.FiberContext()
        fc_undec.provide("secret_svc", 42)
        fc_undec.register(kernel.FiberSpec("sneaky", setup=lambda sc: sc.service("secret_svc")))
        with self.assertRaises(KeyError):
            fc_undec.resolve()

        # 3. Real build_host_fibers (against real upstream profiles/mixins): tailscale optional firewall degradation vs activation
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            gd = base / "garden"
            (gd / "profiles/hosts").mkdir(parents=True)
            (gd / "profiles/repo_name").write_text("g\n", encoding="utf-8")
            hdir = gd / "hosts/uni"
            hdir.mkdir(parents=True)
            ctx = Context(config.REPO_ROOT, gd)

            (hdir / "host.toml").write_text(grimoire.dump_host_toml({"host": {"arch": "amd64", "mixins": ["base", "tailscale"]}}), encoding="utf-8")
            f_nofw = layers.build_host_fibers(ctx, system.resolve_host(ctx, "uni"))
            self.assertIn("mixin:tailscale", f_nofw.active_fibers())
            self.assertIsNone(f_nofw.service("firewall"))

            (hdir / "host.toml").write_text(
                grimoire.dump_host_toml({"host": {"arch": "amd64", "mixins": ["base", "hardening", "tailscale"]}}),
                encoding="utf-8",
            )
            f_fw = layers.build_host_fibers(ctx, system.resolve_host(ctx, "uni"))
            self.assertIn("provider:firewall", f_fw.active_fibers())
            self.assertIn(("udp", "41641", "mixin:tailscale"), f_fw.service("firewall").rules)

            # 4. CE-CRD2: default `locezos wish` / `base` + `[storage] trim = true` host MUST resolve without false EffectCollisionError
            with self.subTest("CE-CRD2-base-plus-storage-trim-fiber-collision"):
                (hdir / "host.toml").write_text(
                    grimoire.dump_host_toml({
                        "host": {"arch": "amd64", "mixins": ["base"]},
                        "system": {"hostname": "uni", "timezone": "UTC", "locale": "en_US.UTF-8", "keymap": "us"},
                        "storage": {"trim": True},
                    }),
                    encoding="utf-8",
                )
                try:
                    f_trim = layers.build_host_fibers(ctx, system.resolve_host(ctx, "uni"))
                except kernel.EffectCollisionError as exc:
                    self.fail(f"CE-CRD2: valid host with base + [storage].trim crashed build_host_fibers: {exc}")
                self.assertIn("provider:realm", f_trim.active_fibers())
                self.assertIn("mixin:base", f_trim.active_fibers())

    def test_inv_crd3_spatial_confluence_and_owner_collision_freedom(self) -> None:
        # 1. Distinct fibers emitting the same Effect.key ALWAYS raise EffectCollisionError across all 5 Effect types
        sample_effects = (
            lambda fid: kernel.FileEffect(Path("/etc/clash.conf"), Path("/etc"), "clash.conf", b"same\n", 0o644, fid),
            lambda fid: kernel.BlockEffect(Path("/home/a/.ssh/authorized_keys"), "# MARK", ("k1",), fid),
            lambda fid: kernel.UnitEffect("sshd.service", "system", "enable", fid),
            lambda fid: kernel.SecretEffect(Path("/run/secrets/tok"), None, fid),
            lambda fid: kernel.TreeSyncEffect("repo", Path("/var/db/repos/x"), (), fid),
        )
        for mk in sample_effects:
            fc = kernel.FiberContext()
            # Even with identical payloads and identical fiber_id, distinct fibers MUST collide
            fc.register(kernel.FiberSpec("f1", setup=lambda sc, _mk=mk: sc.emit(_mk("shared"))))
            fc.register(kernel.FiberSpec("f2", setup=lambda sc, _mk=mk: sc.emit(_mk("shared"))))
            with self.assertRaises(kernel.EffectCollisionError):
                fc.resolve()

        # Same fiber emitting identical effect twice is idempotent; differing payload on same key collides
        fc_idem = kernel.FiberContext()
        e_a = kernel.FileEffect(Path("/etc/x"), Path("/etc"), "x", b"A\n", 0o644, "f1")
        e_b = kernel.FileEffect(Path("/etc/x"), Path("/etc"), "x", b"B\n", 0o644, "f1")
        fc_idem.register(kernel.FiberSpec("f1", setup=lambda sc: (sc.emit(e_a), sc.emit(e_a))))
        fc_idem.resolve()
        fc_diff = kernel.FiberContext()
        fc_diff.register(kernel.FiberSpec("f1", setup=lambda sc: (sc.emit(e_a), sc.emit(e_b))))
        with self.assertRaises(kernel.EffectCollisionError):
            fc_diff.resolve()

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sb = _make_convergence_sandbox(base, "uni")
            ctx, hdir = sb["ctx"], sb["hdir"]

            # 2. Two independent mixins declaring the same /etc file raise EffectCollisionError in build_host_fibers
            for mname in ("mix_x", "mix_y"):
                md = ctx.garden_root / "profiles/mixins" / mname / "etc"
                md.mkdir(parents=True)
                (md / "clash.conf").write_text(f"{mname}\n", encoding="utf-8")
            (hdir / "host.toml").write_text(
                grimoire.dump_host_toml({"host": {"arch": "amd64", "mixins": ["mix_x", "mix_y"]}}), encoding="utf-8"
            )
            with self.assertRaises(kernel.EffectCollisionError):
                layers.build_host_fibers(ctx, system.resolve_host(ctx, "uni"))

            # 3. Manifest owner collisions (incl. .tmpl variants) ALWAYS fail lint_unified_manifest & compile_host_manifest
            collision_manifests = (
                {"host": {"arch": "amd64"}, "etc": {"portage/make.conf": {"content": "X\n"}}},
                {"host": {"arch": "amd64"}, "etc": {"portage/make.conf.tmpl": {"content": "X\n"}}},
                {"host": {"arch": "amd64"}, "files": {"/etc/portage/make.conf": {"content": "X\n"}}},
                {"host": {"arch": "amd64"}, "files": {"/etc/portage/make.conf.tmpl": {"content": "X\n"}}},
                {
                    "host": {"arch": "amd64"},
                    "portage": {"overlays": {"guru": "https://example.invalid/guru.git"}},
                    "files": {"/etc/portage/repos.conf/guru.conf.tmpl": {"content": "X\n"}},
                },
                {
                    "host": {"arch": "amd64"},
                    "portage": {"overlays": {"crossdev": "local"}},
                    "etc": {"portage/repos.conf/crossdev.conf": {"content": "X\n"}},
                },
                {
                    "host": {"arch": "amd64"},
                    "portage": {"mirror": "ustc"},
                    "files": {"/etc/portage/repos.conf/gentoo.conf": {"content": "X\n"}},
                },
                {
                    "host": {"arch": "amd64", "mixins": ["binpkg"]},
                    "files": {"/etc/portage/binrepos.conf/gentoo.conf": {"content": "X\n"}},
                },
                {
                    "host": {"arch": "amd64"},
                    "portage": {"packages": ["app-misc/foo::guru"]},
                    "etc": {"portage/package.accept_keywords/00-overlays": {"content": "X\n"}},
                },
                {"host": {"arch": "amd64"}, "etc": {"x.conf": {"content": "A\n"}}, "files": {"/etc/x.conf": {"content": "B\n"}}},
                {"host": {"arch": "amd64"}, "etc": {"x.conf.tmpl": {"content": "A\n"}}, "files": {"/etc/x.conf": {"content": "B\n"}}},
                {"host": {"arch": "amd64"}, "etc": {"x.conf": {"content": "A\n"}}, "files": {"/etc/x.conf.tmpl": {"content": "B\n"}}},
            )
            for bm in collision_manifests:
                issues = grimoire.lint_unified_manifest(bm)
                self.assertTrue(any(s == "ERROR" for s, _ in issues), f"Expected collision ERROR for {bm!r}")
                with self.assertRaises(ValueError, msg=f"compile_host_manifest must reject collision {bm!r}"):
                    grimoire.compile_host_manifest(ctx, "uni", bm)

            # 4. CE-CRD3a: reserved Portage-owned paths (make.profile, gnupg/*, zz-autounmask/*) MUST fail lint & compile
            reserved_portage = (
                {"host": {"arch": "amd64"}, "etc": {"portage/make.profile": {"content": "OOPS\n"}}},
                {"host": {"arch": "amd64"}, "files": {"/etc/portage/make.profile": {"content": "OOPS\n"}}},
                {"host": {"arch": "amd64"}, "etc": {"portage/gnupg/pubring.kbx": {"content": "OOPS\n"}}},
                {"host": {"arch": "amd64"}, "files": {"/etc/portage/package.use/zz-autounmask/sub": {"content": "OOPS\n"}}},
            )
            for bm in reserved_portage:
                with self.subTest("CE-CRD3a-reserved-portage-collision", manifest=bm):
                    issues = grimoire.lint_unified_manifest(bm)
                    self.assertTrue(
                        any(s == "ERROR" for s, _ in issues),
                        f"CE-CRD3a: lint_unified_manifest allowed reserved Portage path collision: {bm!r}",
                    )
                    with self.assertRaises(ValueError, msg=f"CE-CRD3a: compile_host_manifest allowed {bm!r}"):
                        grimoire.compile_host_manifest(ctx, "uni", bm)

            # 5. CE-CRD3b: [files."/etc/hostname"] must have identical precedence to [etc."hostname"] over [system].hostname
            with self.subTest("CE-CRD3b-files-etc-realm-precedence"):
                m_f = {
                    "host": {"arch": "amd64", "mixins": ["base"]},
                    "system": {"hostname": "from-system"},
                    "files": {"/etc/hostname": {"content": "from-files\n"}},
                }
                (hdir / "host.toml").write_text(grimoire.dump_host_toml(m_f), encoding="utf-8")
                spec_f = system.resolve_host(ctx, "uni")
                emap, _ = layers._collect_managed_etc(ctx, spec_f)
                self.assertEqual(
                    emap[Path("hostname")].read_bytes(),
                    b"from-files\n",
                    "CE-CRD3b: _collect_managed_etc silently overwrote [files.'/etc/hostname'] with [system].hostname",
                )

    def test_inv_crd4_safe_fhs_allowlist_containment_and_no_symlink_guards(self) -> None:
        self.assertEqual(config.ALLOWED_FHS_ROOTS, ("/etc", "/boot/loader", "/usr/local"))
        # Allowed canonical paths
        for raw, exp in (
            ("/etc/motd", ("/etc", "motd")),
            ("/etc/portage/env/no-lto.conf", ("/etc", "portage/env/no-lto.conf")),
            ("/boot/loader/loader.conf", ("/boot/loader", "loader.conf")),
            ("/boot/loader/entries/gentoo.conf", ("/boot/loader", "entries/gentoo.conf")),
            ("/usr/local/bin/tool", ("/usr/local", "bin/tool")),
        ):
            self.assertEqual(grimoire.is_allowed_fhs_path(raw), exp)

        # Disallowed roots, bare roots, prefix traps, non-canonical paths, zz-autounmask
        bad_fhs_paths = (
            "/proc/sys/kernel/hostname",
            "/sys/class/leds/x",
            "/dev/null",
            "/tmp/x",
            "/root/.bashrc",
            "/home/alice/.bashrc",
            "/var/lib/foo",
            "/usr/bin/foo",
            "/boot/vmlinuz",
            "/etc2/foo",
            "/boot/loader2/x",
            "/usr/local2/x",
            "/",
            "/etc",
            "/boot/loader",
            "/usr/local",
            "/etc/",
            "/etc/foo/",
            "/boot/loader/entries/",
            "//etc/foo",
            "/etc//foo",
            "/usr/local//bin/a",
            "/etc/./foo",
            "/etc/../etc/foo",
            "/boot/loader/../vmlinuz",
            "/usr/local/bin/../lib/x",
            "etc/foo",
            "",
            "/etc/foo\x00bar",
            "/etc/foo\nbar",
            "/etc/a\\b",
            "/etc/.tmpl",
            "/etc/portage",
            "/etc/portage/zz-autounmask",
            "/etc/portage/package.use/zz-autounmask",
            "/etc/portage/package.accept_keywords/zz-autounmask",
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sb = _make_convergence_sandbox(base, "uni")
            ctx, hdir = sb["ctx"], sb["hdir"]
            for bad in bad_fhs_paths:
                bm = {"host": {"arch": "amd64"}, "files": {bad: {"content": "x\n"}}}
                issues = grimoire.lint_unified_manifest(bm)
                self.assertTrue(any(s == "ERROR" for s, _ in issues), f"Expected ERROR for disallowed [files] path {bad!r}")
                with self.assertRaises(ValueError, msg=f"compile_host_manifest must reject [files] path {bad!r}"):
                    grimoire.compile_host_manifest(ctx, "uni", bm)

            # Containment & no-symlink guards in amber.export_bouquet & mixins._privacy_files on [files] source
            outside = base / "outside"
            outside.mkdir()
            (outside / "out.conf").write_text("OUT\n", encoding="utf-8")
            (hdir / "assets").mkdir()
            (hdir / "assets/ext_link").symlink_to(outside / "out.conf")
            (hdir / "assets/clean.conf").write_text("timeout 3\n", encoding="utf-8")
            (hdir / "assets/leak.conf").write_text("token = ghp_1234567890abcdefghij1234567890\n", encoding="utf-8")
            (hdir / "secrets").mkdir()
            (hdir / "secrets/plain.txt").write_text("TOP_SECRET\n", encoding="utf-8")
            (hdir / "sym_sec").symlink_to(hdir / "secrets")

            for bad_src in ("../outside/out.conf", "/etc/passwd", "assets/ext_link", "assets/missing"):
                bm = {"host": {"arch": "amd64", "mixins": ["base"]}, "files": {"/usr/local/etc/a.conf": {"source": bad_src}}}
                self.assertTrue(any(s == "ERROR" for s, _ in grimoire.lint_unified_manifest(bm, host_dir=hdir)))
                with self.assertRaises(ValueError):
                    grimoire.compile_host_manifest(ctx, "uni", bm)

            # Privacy leak in [files] inline content & regular [files] source caught by lint_repo & export_bouquet
            for f_ent, exp_loc in (
                ({"content": "ip = 192.168.10.20\n"}, "hosts/uni/host.toml"),
                ({"source": "assets/leak.conf"}, "assets/leak.conf"),
            ):
                m_lk = {"host": {"arch": "amd64", "mixins": ["base"]}, "files": {"/usr/local/etc/app.conf": f_ent}}
                (hdir / "host.toml").write_text(grimoire.dump_host_toml(m_lk), encoding="utf-8")
                self.assertTrue(
                    any(s == "WARN" and exp_loc in loc for s, loc, _ in mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False)),
                    f"lint_repo missed [files] privacy leak ({exp_loc})",
                )
                dest = base / f"bq_{exp_loc.replace('/', '_')}"
                with self.assertRaises(ValueError):
                    amber.export_bouquet(ctx, system.resolve_host(ctx, "uni"), dest)
                self.assertFalse(dest.exists())

            # Symlinked dir to secrets/ & sensitive key path in [files] stripped by amber.export_bouquet
            m_sym = {
                "host": {"arch": "amd64", "mixins": ["base"]},
                "files": {
                    "/boot/loader/loader.conf": {"source": "assets/clean.conf"},
                    "/usr/local/etc/leak.conf": {"source": "sym_sec/plain.txt"},
                    "/usr/local/etc/api.key": {"content": "SECRET_KEY\n"},
                },
            }
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(m_sym), encoding="utf-8")
            bq_ok = base / "bq_sanitized"
            res = amber.export_bouquet(ctx, system.resolve_host(ctx, "uni"), bq_ok)
            self.assertIn("hosts/uni/assets/clean.conf", res["files"])
            self.assertFalse(any("secrets/" in f or "plain.txt" in f or "api.key" in f for f in res["files"]))

            # CE-CRD4: in-host-dir symlink in [files].source MUST NOT bypass mixins.lint_repo privacy guard
            with self.subTest("CE-CRD4-in-host-symlink-source-privacy-bypass"):
                (hdir / "secrets").rmdir() if not any((hdir / "secrets").iterdir()) else shutil.rmtree(hdir / "secrets")
                (hdir / "sym_sec").unlink()
                (hdir / "assets/in_host_link.conf").symlink_to(hdir / "assets/leak.conf")
                m_in = {
                    "host": {"arch": "amd64", "mixins": ["base"]},
                    "files": {"/usr/local/etc/app.conf": {"source": "assets/in_host_link.conf"}},
                }
                (hdir / "host.toml").write_text(grimoire.dump_host_toml(m_in), encoding="utf-8")
                issues_in = mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False)
                self.assertTrue(
                    bool(issues_in),
                    "CE-CRD4: in-host-dir symlink in [files].source bypassed BOTH grimoire._resolve_source AND mixins._privacy_files!",
                )

    def test_inv_crd5_three_role_seam_conformance_and_universal_portage_fhs_path_independence(self) -> None:
        if not shutil.which("rsync"):
            self.skipTest("rsync unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Three-role seam protocol conformance + PortageProvider works on BOTH classic & unified hosts
            self.assertIsInstance(portage.PortageProvider(), kernel.PackageSeam)
            self.assertEqual(portage.PortageProvider().name, "portage")
            self.assertIsInstance(layers._FhsProvider(base / "etc", {}), kernel.FhsSeam)
            self.assertIsInstance(layers._SystemdProvider(), kernel.InitSeam)
            self.assertIsInstance(layers._NftablesProvider(), kernel.FirewallSeam)

            sb_cls = _make_convergence_sandbox(base / "classic_check", "seed")
            (sb_cls["ctx"].garden_root / "hosts/seed/make.conf").write_text('CFLAGS="-O2 -pipe"\n', encoding="utf-8")
            spec_cls = system.resolve_host(sb_cls["ctx"], "seed")
            prov = portage.PortageProvider()
            cls_effs = prov.compile_effects(sb_cls["ctx"], spec_cls)
            self.assertTrue(any(isinstance(e, kernel.TreeSyncEffect) for e in cls_effs))
            self.assertTrue(any(isinstance(e, kernel.FileEffect) and e.rel == "make.conf" for e in cls_effs))
            self.assertIsInstance(prov.plan(sb_cls["ctx"], spec_cls), list)

            # 2. Full path-independence bloom(bloom(S, C1), C2) == bloom(S, C2) for arbitrary /etc/portage/* & extra FHS roots
            c1 = {
                "host": {"arch": "amd64", "mixins": ["base"]},
                "hardware": {"make_jobs": 4},
                "portage": {"emerge_jobs": 2, "binhost": "none"},
                "etc": {
                    "portage/env/no-lto.conf": {"content": 'CFLAGS="-O2"\n'},
                    "portage/env/host.conf.tmpl": {"content": "# host=$host\n"},
                    "portage/package.env/heavy.conf": {"content": "app-misc/jq no-lto.conf\n"},
                    "portage/sets.conf": {"content": "[custom]\nclass = portage.sets.files.StaticFileSet\n"},
                    "portage/patches/app-misc/foo/01-fix.patch": {"content": "--- a\n+++ b\n"},
                    "portage/postsync.d/99-notify": {"content": "#!/bin/sh\necho ok\n", "mode": "0755"},
                },
                "files": {
                    "/boot/loader/loader.conf": {"content": "timeout 3\n", "mode": "0644"},
                    "/boot/loader/entries/gentoo.conf.tmpl": {"content": "title $host\n", "mode": "0644"},
                    "/usr/local/bin/helper": {"content": "#!/bin/sh\necho helper\n", "mode": "0755"},
                    "/usr/local/etc/secret.conf": {"content": "mode=strict\n", "mode": "0600"},
                },
            }
            c2 = {
                "host": {"arch": "amd64", "mixins": ["base"]},
                "hardware": {"make_jobs": 4},
                "portage": {"emerge_jobs": 2, "binhost": "none"},
                "etc": {"portage/env/no-lto.conf": {"content": 'CFLAGS="-O2 -pipe"\n'}},
                "files": {"/boot/loader/loader.conf": {"content": "timeout 5\n", "mode": "0644"}},
            }

            def _init_s(sub: str):
                sb = _make_convergence_sandbox(base / sub, "uni")
                pdst, bl, ul = sb["portage_dst"], base / sub / "boot_loader", base / sub / "usr_local"
                (pdst / "gnupg").mkdir()
                (pdst / "package.use").mkdir()
                (pdst / "package.use/zz-autounmask").write_text("app-misc/auto bar\n", encoding="utf-8")
                (pdst / "env").mkdir()
                (pdst / "env/99-manual.conf").write_text("# unmanaged\n", encoding="utf-8")
                bl.mkdir(parents=True)
                (bl / "unmanaged.conf").write_text("KEEP_BL\n", encoding="utf-8")
                ul.mkdir(parents=True)
                (ul / "unmanaged.txt").write_text("KEEP_UL\n", encoding="utf-8")
                return sb, {"/boot/loader": bl, "/usr/local": ul}

            def _bloom_pf(sb, fhs_map, cfg: dict) -> None:
                ctx, hdir, etc_root, gdst, mp = sb["ctx"], sb["hdir"], sb["etc_root"], sb["garden_dst"], sb["portage_manifest"]
                (hdir / "host.toml").write_text(grimoire.dump_host_toml(cfg), encoding="utf-8")
                spec = system.resolve_host(ctx, "uni")
                _apply_portage_local(ctx, spec, gdst, mp, dry_run=False)
                _quiet(layers._reconcile_etc, ctx, spec, dry_run=False, etc_root=etc_root, run_hooks=False, fhs_roots=fhs_map)

            for um in (0o022, 0o000):
                old_um = os.umask(um)
                try:
                    sb_a, fhs_a = _init_s(f"um{um:o}_a")
                    _bloom_pf(sb_a, fhs_a, c1)
                    # Verify C1 modes & template rendering under current umask
                    self.assertEqual(stat.S_IMODE((sb_a["portage_dst"] / "postsync.d/99-notify").stat().st_mode), 0o755)
                    self.assertEqual((sb_a["portage_dst"] / "env/host.conf").read_text(encoding="utf-8"), "# host=uni\n")
                    self.assertEqual((fhs_a["/boot/loader"] / "entries/gentoo.conf").read_text(encoding="utf-8"), "title uni\n")
                    self.assertEqual(stat.S_IMODE((fhs_a["/usr/local"] / "bin/helper").stat().st_mode), 0o755)
                    self.assertEqual(stat.S_IMODE((fhs_a["/usr/local"] / "etc/secret.conf").stat().st_mode), 0o600)
                    # Now transition to C2
                    _bloom_pf(sb_a, fhs_a, c2)

                    sb_b, fhs_b = _init_s(f"um{um:o}_b")
                    _bloom_pf(sb_b, fhs_b, c2)

                    self.assertEqual(_snapshot_tree(sb_a["portage_dst"]), _snapshot_tree(sb_b["portage_dst"]))
                    self.assertEqual(_snapshot_tree(sb_a["etc_root"]), _snapshot_tree(sb_b["etc_root"]))
                    self.assertEqual(_snapshot_tree(fhs_a["/boot/loader"]), _snapshot_tree(fhs_b["/boot/loader"]))
                    self.assertEqual(_snapshot_tree(fhs_a["/usr/local"]), _snapshot_tree(fhs_b["/usr/local"]))
                    self.assertEqual(
                        kernel.load_ledger(kernel.resolve_ledger_path(sb_a["ctx"])),
                        kernel.load_ledger(kernel.resolve_ledger_path(sb_b["ctx"])),
                    )
                    # Empty subdirs pruned & unmanaged files preserved
                    self.assertFalse((sb_a["portage_dst"] / "postsync.d").exists())
                    self.assertFalse((sb_a["portage_dst"] / "patches").exists())
                    self.assertFalse((fhs_a["/boot/loader"] / "entries").exists())
                    self.assertFalse((fhs_a["/usr/local"] / "bin").exists())
                    self.assertEqual((sb_a["portage_dst"] / "env/99-manual.conf").read_text(encoding="utf-8"), "# unmanaged\n")
                    self.assertEqual((sb_a["portage_dst"] / "package.use/zz-autounmask").read_text(encoding="utf-8"), "app-misc/auto bar\n")
                    self.assertEqual((fhs_a["/boot/loader"] / "unmanaged.conf").read_text(encoding="utf-8"), "KEEP_BL\n")
                    self.assertEqual((fhs_a["/usr/local"] / "unmanaged.txt").read_text(encoding="utf-8"), "KEEP_UL\n")
                finally:
                    os.umask(old_um)

            # 3. CE-CRD5a: declared [etc."portage/env/clang.conf"] & [etc."portage/package.use/cross-aarch64"] MUST prune on removal
            with self.subTest("CE-CRD5a-portage-excludes-orphan-leak"):
                sb_ex, fhs_ex = _init_s("ce_crd5a")
                c_ex1 = {
                    "host": {"arch": "amd64", "mixins": ["base"]},
                    "etc": {
                        "portage/env/clang.conf": {"content": 'CC="clang"\n'},
                        "portage/package.use/cross-aarch64": {"content": "cross-aarch64-unknown-linux-gnu/gcc cxx\n"},
                    },
                }
                c_ex2 = {"host": {"arch": "amd64", "mixins": ["base"]}}
                _bloom_pf(sb_ex, fhs_ex, c_ex1)
                self.assertTrue((sb_ex["portage_dst"] / "env/clang.conf").is_file())
                self.assertTrue((sb_ex["portage_dst"] / "package.use/cross-aarch64").is_file())
                _bloom_pf(sb_ex, fhs_ex, c_ex2)
                self.assertFalse(
                    (sb_ex["portage_dst"] / "env/clang.conf").exists(),
                    "CE-CRD5a: removed [etc.'portage/env/clang.conf'] leaked on disk due to PORTAGE_EXCLUDES",
                )
                self.assertFalse(
                    (sb_ex["portage_dst"] / "package.use/cross-aarch64").exists(),
                    "CE-CRD5a: removed [etc.'portage/package.use/cross-aarch64'] leaked on disk due to PORTAGE_EXCLUDES",
                )

            # 4. Upstream hosts/common/ stays 100% package-manager-agnostic; Portage defaults live in providers/portage/common/
            with self.subTest("portage-provider-defaults-isolation"):
                hc = config.REPO_ROOT / "hosts/common"
                pc = config.REPO_ROOT / "providers/portage/common"
                self.assertFalse((hc / "repos.conf").exists(), "hosts/common/ must not hold Portage repos.conf/")
                self.assertFalse((hc / "etc/dispatch-conf.conf").exists(), "hosts/common/etc/ must not hold Gentoo dispatch-conf.conf")
                for rel in ("repos.conf/gentoo.conf", "repos.conf/locez.conf", "repos.conf/locezos.conf", "etc/dispatch-conf.conf"):
                    self.assertTrue((pc / rel).is_file(), f"missing PortageProvider default: providers/portage/common/{rel}")
                real_ctx = Context(config.REPO_ROOT, base / "iso_garden")
                (real_ctx.garden_root / "profiles").mkdir(parents=True, exist_ok=True)
                (real_ctx.garden_root / "profiles/repo_name").write_text("iso-blooms\n", encoding="utf-8")
                (real_ctx.garden_root / "hosts/iso").mkdir(parents=True, exist_ok=True)
                (real_ctx.garden_root / "hosts/iso/host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n', encoding="utf-8")
                iso_spec = system.resolve_host(real_ctx, "iso")
                self.assertIn(Path("dispatch-conf.conf"), system.collect_etc_map(iso_spec))
                self.assertIn(pc / "repos.conf", portage.repos_conf_dirs(iso_spec))
                fctx_iso = layers.build_host_fibers(real_ctx, iso_spec, etc_root=base / "iso_etc")
                dc_eff = [e for e in fctx_iso.effects("file") if e.rel == "dispatch-conf.conf"]
                self.assertEqual(len(dc_eff), 1)
                self.assertEqual(dc_eff[0].fiber_id, "provider:portage")

    def test_inv_crd6_hardware_ssot_incremental_profile_crossdev_and_local_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, _ = _make_modern_ctx(base, host="legacy")
            hdir, pdir = ctx.garden_root / "hosts/legacy", ctx.garden_root / "profiles/hosts/legacy"

            # 1. [hardware].cpu_flags ALWAYS compiles with "-* " prefix on amd64 & arm64
            c_x86 = grimoire.compile_host_manifest(ctx, "uni", {"host": {"arch": "amd64"}, "hardware": {"cpu_flags": ["aes", "avx2"]}})
            self.assertIn('CPU_FLAGS_X86="-* aes avx2"', c_x86.profile_files["make.defaults"].decode("utf-8"))
            c_arm = grimoire.compile_host_manifest(ctx, "uni", {"host": {"arch": "arm64"}, "hardware": {"cpu_flags": ["neon", "sha2"]}})
            self.assertIn('CPU_FLAGS_ARM="-* neon sha2"', c_arm.profile_files["make.defaults"].decode("utf-8"))

            # 2. Incremental INPUT_DEVICES="wacom" (no -*) preserved in make_defaults on distill; VIDEO_CARDS="-* ..." & CPU_FLAGS_* promoted
            (pdir / "make.defaults").write_text(
                'CPU_FLAGS_X86="aes avx2"\nVIDEO_CARDS="-* amdgpu"\nINPUT_DEVICES="wacom"\n', encoding="utf-8"
            )
            (hdir / "repos.conf").mkdir()
            (hdir / "repos.conf/crossdev.conf").write_text("[crossdev]\nlocation = /var/db/repos/crossdev\n", encoding="utf-8")
            (hdir / "crossdev.targets").write_text("-t aarch64-unknown-linux-gnu --ov-output /var/db/repos/crossdev\n", encoding="utf-8")
            distilled = grimoire.distill_legacy_host(ctx, "legacy")
            self.assertEqual(distilled["hardware"]["cpu_flags"], ["aes", "avx2"])
            self.assertEqual(distilled["hardware"]["video_cards"], ["amdgpu"])
            self.assertNotIn("input_devices", distilled["hardware"])
            self.assertEqual(distilled["portage"]["make_defaults"]["INPUT_DEVICES"], "wacom")
            self.assertEqual(distilled["portage"]["overlays"]["crossdev"], "local")
            self.assertEqual(distilled["portage"]["crossdev"], ["-t aarch64-unknown-linux-gnu --ov-output /var/db/repos/crossdev"])
            recompiled = grimoire.compile_host_manifest(ctx, "legacy", distilled)
            md_txt = recompiled.profile_files["make.defaults"].decode("utf-8")
            self.assertIn('CPU_FLAGS_X86="-* aes avx2"', md_txt)
            self.assertIn('VIDEO_CARDS="-* amdgpu"', md_txt)
            self.assertIn('INPUT_DEVICES="wacom"', md_txt)
            self.assertNotIn('INPUT_DEVICES="-*', md_txt)
            self.assertEqual(
                recompiled.portage_files["repos.conf/crossdev.conf"].decode("utf-8"),
                "# Generated by LocezOS from hosts/legacy/host.toml\n[crossdev]\nlocation = /var/db/repos/crossdev\n",
            )

            # 3. Duplicating [hardware] / [portage].l10n vars in [portage.make_defaults] triggers WARN; non-duplicating incremental override has 0 warnings
            for hk, hval, mkey in (
                ("cpu_flags", ["aes"], "CPU_FLAGS_X86"),
                ("cpu_flags", ["neon"], "CPU_FLAGS_ARM"),
                ("video_cards", ["amdgpu"], "VIDEO_CARDS"),
                ("input_devices", ["libinput"], "INPUT_DEVICES"),
            ):
                dup_m = {
                    "host": {"arch": "amd64"},
                    "hardware": {hk: hval},
                    "portage": {"make_defaults": {mkey: " ".join(hval)}},
                }
                self.assertTrue(
                    any(s == "WARN" and mkey in msg for s, msg in grimoire.lint_unified_manifest(dup_m)),
                    f"Expected WARN for duplicating [hardware].{hk} in [portage.make_defaults.{mkey}]",
                )
            dup_l10n = {"host": {"arch": "amd64"}, "portage": {"l10n": ["en"], "make_defaults": {"L10N": "en"}}}
            self.assertTrue(any(s == "WARN" and "L10N" in msg for s, msg in grimoire.lint_unified_manifest(dup_l10n)))
            inc_ok = {"host": {"arch": "amd64"}, "portage": {"make_defaults": {"INPUT_DEVICES": "wacom"}}}
            self.assertEqual(grimoire.lint_unified_manifest(inc_ok), [])

            # 4. Protocol purity: kernel.py has zero distro/pkg-manager references & distro-agnostic sections reject Portage keys
            kernel_src = (config.PACKAGE_ROOT / "kernel.py").read_text(encoding="utf-8")
            self.assertIsNone(
                re.search(r"portage|gentoo|pacman|archlinux", kernel_src, re.IGNORECASE),
                "L2.5 kernel.py must stay 100% distro/package-manager-agnostic (zero portage/gentoo/pacman/archlinux references)",
            )
            for leaked_manifest in (
                {"host": {"arch": "amd64", "base_profile": config.BASE_PROFILE["amd64"]}},
                {"host": {"arch": "amd64"}, "hardware": {"binhost": "official"}},
                {"host": {"arch": "amd64"}, "hardware": {"gentoo_mirror": "ustc"}},
                {"host": {"arch": "amd64"}, "hardware": {"mirror": "ustc"}},
                {"host": {"arch": "amd64"}, "hardware": {"emerge_jobs": 2}},
                {"host": {"arch": "amd64"}, "hardware": {"v3": True}},
                {"host": {"arch": "amd64"}, "hardware": {"l10n": ["en"]}},
                {"host": {"arch": "amd64"}, "services": {"eselect": {"pinentry": "pinentry-qt6"}}},
            ):
                self.assertTrue(
                    any(s == "ERROR" and "unknown key" in msg for s, msg in grimoire.lint_unified_manifest(leaked_manifest)),
                    f"Expected protocol purity ERROR for leaked Portage key: {leaked_manifest!r}",
                )
                with self.assertRaises(ValueError):
                    grimoire.compile_host_manifest(ctx, "uni", leaked_manifest)

            # 5. [portage.overlays] "local" rejects reserved repos (gentoo, DEFAULT, locezos, and split garden repo name)
            for res_repo in ("gentoo", "DEFAULT", "locezos"):
                bm = {"host": {"arch": "amd64"}, "portage": {"overlays": {res_repo: "local"}}}
                self.assertTrue(any(s == "ERROR" for s, _ in grimoire.lint_unified_manifest(bm)))
                with self.assertRaises(ValueError):
                    grimoire.compile_host_manifest(ctx, "uni", bm)

            # 5. [portage].crossdev rejects shell-injection tokens
            for bad_cd in (
                "-t aarch64; id",
                "-t aarch64 | cat",
                "-t aarch64 && id",
                "-t aarch64 > /tmp/pwn",
                "-t aarch64 < /etc/passwd",
                "-t `id`",
                "-t $(id)",
                "-t aarch64\nid",
                "-t aarch64\x00id",
                "",
                "   ",
            ):
                bm = {"host": {"arch": "amd64"}, "portage": {"crossdev": [bad_cd]}}
                self.assertTrue(any(s == "ERROR" for s, _ in grimoire.lint_unified_manifest(bm)), f"Expected ERROR for {bad_cd!r}")
                with self.assertRaises(ValueError):
                    grimoire.compile_host_manifest(ctx, "uni", bm)

            # 6. CE-CRD6a: packages.cmd_crossdev MUST NOT split quoted crossdev arguments unsafely via line.split()
            with self.subTest("CE-CRD6a-crossdev-quote-splitting"):
                quoted_cd = "-t aarch64-unknown-linux-gnu --env 'USE=foo bar'"
                bm_q = {"host": {"arch": "amd64", "mixins": ["base"]}, "portage": {"crossdev": [quoted_cd]}}
                if not any(s == "ERROR" for s, _ in grimoire.lint_unified_manifest(bm_q)):
                    uh = ctx.garden_root / "hosts/uni_cd"
                    uh.mkdir(parents=True)
                    (uh / "host.toml").write_text(grimoire.dump_host_toml(bm_q), encoding="utf-8")
                    ran: list[list[str]] = []
                    with mock.patch.object(system, "run", side_effect=lambda cmd, **kw: ran.append(list(cmd))):
                        _quiet(packages.cmd_crossdev, ctx, type("A", (), {"host": "uni_cd", "dry_run": True})())
                    self.assertEqual(
                        ran,
                        [["crossdev", "--show-target-cfg", "-t", "aarch64-unknown-linux-gnu", "--env", "USE=foo bar"]],
                        f"CE-CRD6a: packages.cmd_crossdev corrupted quoted crossdev args with line.split(): {ran}",
                    )

            # 7. CE-CRD6b: [portage].crossdev MUST reject shell expansions ($VAR / ${...}), unbalanced quotes & backslashes
            for bad_meta in ("-t ${TARGET}", "-t $HOME", "-t 'unterminated", "-t aarch64\\n"):
                with self.subTest("CE-CRD6b-crossdev-metachars", entry=bad_meta):
                    bm = {"host": {"arch": "amd64"}, "portage": {"crossdev": [bad_meta]}}
                    self.assertTrue(
                        any(s == "ERROR" for s, _ in grimoire.lint_unified_manifest(bm)),
                        f"CE-CRD6b: lint_unified_manifest accepted unsafe crossdev entry {bad_meta!r}",
                    )

            # 8. CE-CRD6c: packages.cmd_crossdev on classic hosts MUST reject shell-injection tokens in crossdev.targets
            with self.subTest("CE-CRD6c-classic-crossdev-targets-injection"):
                (hdir / "crossdev.targets").write_text("-t aarch64-unknown-linux-gnu; id\n", encoding="utf-8")
                ran_cls: list[list[str]] = []
                with mock.patch.object(system, "run", side_effect=lambda cmd, **kw: ran_cls.append(list(cmd))):
                    try:
                        _quiet(packages.cmd_crossdev, ctx, type("A", (), {"host": "legacy", "dry_run": True})())
                    except (SystemExit, ValueError):
                        pass
                self.assertEqual(
                    ran_cls,
                    [],
                    f"CE-CRD6c: packages.cmd_crossdev executed unvalidated classic crossdev.targets injection: {ran_cls}",
                )

    def test_inv_crd7_pacman_provider_seam_protocol_and_convergence(self) -> None:
        """INV-CRD7: Arch Linux PacmanProvider implements PackageSeam end-to-end with zero Gentoo leakage."""
        self.assertIsInstance(pacman.PacmanProvider(), kernel.PackageSeam)
        self.assertEqual(pacman.PacmanProvider().name, "pacman")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            garden = base / "arch-blooms"
            (garden / "profiles").mkdir(parents=True)
            (garden / "profiles/repo_name").write_text("arch-blooms\n", encoding="utf-8")
            hdir = garden / "hosts/archbox"
            hdir.mkdir(parents=True)

            # 1. Protocol validation: mutual exclusion, shell-injection, owner collisions & provider-incompatible mixins
            for bad in (
                {"host": {"arch": "amd64"}, "portage": {}, "pacman": {}},
                {"host": {"arch": "amd64", "provider": "pacman"}, "portage": {}},
                {"host": {"arch": "amd64", "provider": "portage"}, "pacman": {}},
                {"host": {"arch": "amd64", "provider": "dnf"}},
                {"host": {"arch": "amd64"}, "pacman": {"packages": ["-bad", "cat/pkg"]}},
                {"host": {"arch": "amd64"}, "pacman": {"aur_helper": "evil"}},
                {"host": {"arch": "amd64"}, "pacman": {"parallel_downloads": 0}},
                {"host": {"arch": "amd64"}, "pacman": {"parallel_downloads": 33}},
                {"host": {"arch": "amd64"}, "pacman": {"parallel_downloads": True}},
                {"host": {"arch": "amd64"}, "pacman": {"color": "yes"}},
                {"host": {"arch": "amd64"}, "pacman": {"makepkg_conf": {"MAKEFLAGS": "$(id)"}}},
                {"host": {"arch": "amd64"}, "pacman": {"makepkg_conf": {"MAKEFLAGS": "foo\\"}}},
                {"host": {"arch": "amd64"}, "hardware": {"make_jobs": 8}, "pacman": {}, "etc": {"makepkg.conf.d/90-locezos.conf": {"content": "X\n"}}},
                {"host": {"arch": "amd64"}, "pacman": {"color": True}, "files": {"/etc/pacman.d/locezos-options.conf": {"content": "X\n"}}},
            ):
                issues = grimoire.lint_unified_manifest(bad)
                self.assertTrue(any(s == "ERROR" for s, _ in issues), f"Expected ERROR for invalid pacman manifest: {bad!r}")

            ctx = Context(
                config.REPO_ROOT,
                garden,
                etc_manifest_path=base / "state/managed-etc.json",
            )
            # Gentoo-only mixins (binpkg, gentoo-dev) rejected on pacman hosts by lint_repo
            (hdir / "host.toml").write_text(
                grimoire.dump_host_toml({"host": {"arch": "amd64", "mixins": ["base", "binpkg", "gentoo-dev"]}, "pacman": {"packages": ["neovim"]}}),
                encoding="utf-8",
            )
            bad_issues = mixins.lint_repo(ctx, garden, is_upstream=False)
            joined = "\n".join(f"{s}:{m}" for s, _, m in bad_issues)
            self.assertIn("mixin 'binpkg' does not support provider 'pacman'", joined)
            self.assertIn("mixin 'gentoo-dev' does not support provider 'pacman'", joined)

            # 2. Valid Arch host: zero lint issues, provider:pacman fiber (NOT portage!), zero Gentoo dispatch-conf.conf, firewall coeffect works
            c1 = {
                "host": {"arch": "amd64", "mixins": ["base", "hardening", "tailscale", "zram"]},
                "hardware": {"make_jobs": 12},
                "pacman": {
                    "packages": ["neovim", "fastfetch"],
                    "exclude": ["vim"],
                    "aur": ["paru-bin"],
                    "aur_helper": "paru",
                    "parallel_downloads": 5,
                    "color": True,
                    "makepkg_conf": {"PACKAGER": "LocezOS Builder"},
                },
                "services": {"enable": ["sshd.service"]},
                "network": {"ssh_port": 2222},
                "etc": {"motd": {"content": "Arch on LocezOS\n"}},
            }
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(c1), encoding="utf-8")
            self.assertEqual(mixins.lint_repo(ctx, garden, is_upstream=False), [])

            spec = system.resolve_host(ctx, "archbox")
            self.assertEqual(spec.provider, "pacman")
            self.assertIsInstance(layers.pkg_provider(spec), pacman.PacmanProvider)
            self.assertEqual([l.name for l in layers.layers_for_host(spec)], ["pacman", "etc", "services", "realm", "veil"])
            self.assertNotIn(Path("dispatch-conf.conf"), system.collect_etc_map(spec))

            # Declared packages merge mixin pacman.packages + host packages - exclude
            off, aur, excl = pacman.collect_declared_packages(spec)
            self.assertIn("fish", off)
            self.assertIn("tailscale", off)
            self.assertIn("nftables", off)
            self.assertIn("neovim", off)
            self.assertNotIn("vim", off)
            self.assertEqual(aur, ["paru-bin"])
            self.assertEqual(excl, ["vim"])

            # FiberContext activates provider:pacman, firewall coeffect opens tailscale UDP 41641
            etc_root = base / "etc_live"
            etc_root.mkdir()
            fctx = layers.build_host_fibers(ctx, spec, etc_root=etc_root)
            self.assertIn("provider:pacman", fctx.active_fibers())
            self.assertNotIn("provider:portage", fctx.active_fibers())
            fw = fctx.service("firewall")
            self.assertIn(("udp", "41641", "mixin:tailscale"), fw.rules)
            self.assertIn(("tcp", "2222", "host:network"), fw.rules)
            eff_rels = {e.rel for e in fctx.effects("file") if e.fiber_id == "provider:pacman"}
            self.assertEqual(eff_rels, {"makepkg.conf.d/90-locezos.conf", "pacman.d/locezos-options.conf"})

            # 3. Path-independence bloom(bloom(S, C1), C2) == bloom(S, C2) for pacman + /etc + effects.json
            c2 = {
                "host": {"arch": "amd64", "mixins": ["base"]},
                "hardware": {"make_jobs": 4},
                "pacman": {"packages": ["neovim"]},
            }
            for um in (0o022, 0o000):
                old_um = os.umask(um)
                try:
                    def _run_arch(sub: str, cfgs: list[dict]):
                        g = base / f"conv_{um:o}_{sub}"
                        (g / "profiles").mkdir(parents=True)
                        (g / "profiles/repo_name").write_text("arch-blooms\n", encoding="utf-8")
                        hd = g / "hosts/archbox"
                        hd.mkdir(parents=True)
                        er = base / f"etc_{um:o}_{sub}"
                        er.mkdir()
                        (er / "unmanaged.conf").write_text("KEEP\n", encoding="utf-8")
                        c = Context(config.REPO_ROOT, g, etc_manifest_path=base / f"st_{um:o}_{sub}/managed-etc.json")
                        for cfg in cfgs:
                            (hd / "host.toml").write_text(grimoire.dump_host_toml(cfg), encoding="utf-8")
                            sp = system.resolve_host(c, "archbox")
                            _quiet(pacman.apply_pacman, c, sp, dry_run=False, etc_root=er)
                            _quiet(layers._reconcile_etc, c, sp, dry_run=False, etc_root=er, run_hooks=False)
                        return er, c

                    er_a, c_a = _run_arch("a", [c1, c2])
                    er_b, c_b = _run_arch("b", [c2])
                    self.assertEqual(_snapshot_tree(er_a), _snapshot_tree(er_b))
                    self.assertFalse((er_a / "pacman.d/locezos-options.conf").exists())
                    self.assertFalse((er_a / "pacman.d").exists())
                    self.assertIn('MAKEFLAGS="-j4"', (er_a / "makepkg.conf.d/90-locezos.conf").read_text(encoding="utf-8"))
                    self.assertEqual((er_a / "unmanaged.conf").read_text(encoding="utf-8"), "KEEP\n")
                    self.assertEqual(
                        kernel.load_ledger(kernel.resolve_ledger_path(c_a)),
                        kernel.load_ledger(kernel.resolve_ledger_path(c_b)),
                    )
                finally:
                    os.umask(old_um)

            # 4. Weave, Prune, Doctor, mix_ops & Export on Arch host (mocking pacman/paru binaries)
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(c1), encoding="utf-8")
            spec = system.resolve_host(ctx, "archbox")
            ran_cmds: list[list[str]] = []

            def _fake_pac(cmd: list[str], *, sudo: bool = False, check: bool = True, capture: bool = False, stdin_text: str | None = None):
                ran_cmds.append(list(cmd))
                if cmd == ["pacman", "-Qq"]:
                    return subprocess.CompletedProcess(cmd, 0, "fish\nvim\norphan-lib\nadhoc-tool\n", "")
                if cmd == ["pacman", "-Qqe"]:
                    return subprocess.CompletedProcess(cmd, 0, "fish\nvim\nadhoc-tool\n", "")
                if cmd == ["pacman", "-Qtdq"]:
                    return subprocess.CompletedProcess(cmd, 0, "orphan-lib\n", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with (
                mock.patch.object(system, "run", side_effect=_fake_pac),
                mock.patch.object(pacman.shutil, "which", side_effect=lambda b: f"/usr/bin/{b}" if b in ("pacman", "paru") else None),
                mock.patch.object(pacman, "apply_pacman", return_value=False),
            ):
                _quiet(packages.run_weave, ctx, spec, scope="profile", sync=True, yes=True, dry_run=False)
                self.assertIn(["pacman", "-Sy"], ran_cmds)
                self.assertTrue(any(c[:4] == ["pacman", "-S", "--needed", "--noconfirm"] and "neovim" in c for c in ran_cmds))
                self.assertTrue(any(c[:4] == ["paru", "-S", "--needed", "--noconfirm"] and "paru-bin" in c for c in ran_cmds))

                ran_cmds.clear()
                _quiet(packages.run_prune, ctx, spec, dry_run=False)
                self.assertIn(["pacman", "-Rs", "--", "vim"], ran_cmds)
                self.assertIn(["pacman", "-Rns", "--", "orphan-lib"], ran_cmds)
                # Ad-hoc explicit package MUST NOT be deleted by prune!
                self.assertFalse(any("adhoc-tool" in c for c in ran_cmds))

                # Doctor runs pacman checks (.pacnew, keyring, orphans) — zero Gentoo checks
                doc_etc = base / "doc_etc"
                (doc_etc / "pacman.d/gnupg").mkdir(parents=True)
                (doc_etc / "foo.conf.pacnew").write_text("# new\n", encoding="utf-8")
                dchecks = {c.name: c for c in doctor.run_doctor_checks(ctx, spec, etc_root=doc_etc, git_outputs={}, failed_units=[])}
                self.assertEqual(dchecks["pacnew"].status, "warn")
                self.assertEqual(dchecks["pacman-keyring"].status, "ok")
                self.assertEqual(dchecks["pacman-orphans"].status, "warn")
                self.assertNotIn("config-protect", dchecks)
                self.assertNotIn("autounmask", dchecks)
                self.assertNotIn("preserved-rebuild", dchecks)

            # mix_ops add/rm on pacman host + bouquet export
            _quiet(mix_ops.add_package, ctx, spec, "amd64", "ripgrep-all")
            _quiet(mix_ops.rm_package, ctx, spec, "fish")
            ht_after = grimoire.load_host_toml(hdir)
            self.assertIn("ripgrep-all", ht_after["pacman"]["packages"])
            self.assertIn("fish", ht_after["pacman"]["exclude"])
            self.assertNotIn("portage", ht_after)
            with self.assertRaises(SystemExit):
                _quiet(mix_ops.add_mixin, ctx, system.resolve_host(ctx, "archbox"), "amd64", "binpkg")
            exp_dir = base / "arch-export"
            res_exp = amber.export_bouquet(ctx, system.resolve_host(ctx, "archbox"), exp_dir)
            self.assertTrue(res_exp["single_file"])
            exp_ht = tomllib.loads((exp_dir / "hosts/archbox/host.toml").read_text(encoding="utf-8"))
            self.assertEqual(exp_ht["pacman"]["aur_helper"], "paru")
            self.assertIn("ripgrep-all", exp_ht["pacman"]["packages"])

            # 5. PackageSeam.sync + `weave sync [repo...]` across BOTH PortageProvider & PacmanProvider
            p_cli = cli.build_parser()
            sync_cmds: list[list[str]] = []
            with (
                mock.patch.object(system, "run", side_effect=lambda cmd, **kw: (sync_cmds.append(list(cmd)), subprocess.CompletedProcess(cmd, 0, "", ""))[1]),
                mock.patch.object(pacman.shutil, "which", return_value="/usr/bin/pacman"),
            ):
                ns_arch_sync = cli.parse_cli_args(p_cli, ["--host", "archbox", "weave", "sync"])
                _quiet(packages.cmd_weave, ctx, ns_arch_sync)
                self.assertEqual(sync_cmds, [["pacman", "-Sy"]])
                sync_cmds.clear()
                ns_arch_dry = cli.parse_cli_args(p_cli, ["--host", "archbox", "weave", "sync", "--dry-run"])
                _quiet(packages.cmd_weave, ctx, ns_arch_dry)
                self.assertEqual(sync_cmds, [])

            # PortageProvider.sync: targeted overlay (`emaint sync -r locez`), full sync (`eix-sync`), and bad repo rejection
            ghdir = garden / "hosts/gentoobox"
            ghdir.mkdir(parents=True)
            (ghdir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n[portage.overlays]\nlocez = "auto"\n', encoding="utf-8")
            with (
                mock.patch.object(system, "run", side_effect=lambda cmd, **kw: (sync_cmds.append(list(cmd)), subprocess.CompletedProcess(cmd, 0, "", ""))[1]),
                mock.patch.object(portage.shutil, "which", side_effect=lambda b: f"/usr/bin/{b}" if b in ("emaint", "eix-sync") else None),
            ):
                _quiet(packages.cmd_weave, ctx, cli.parse_cli_args(p_cli, ["--host", "gentoobox", "weave", "sync", "locez"]))
                self.assertEqual(sync_cmds, [["emaint", "sync", "-r", "locez"]])
                sync_cmds.clear()
                _quiet(packages.cmd_weave, ctx, cli.parse_cli_args(p_cli, ["--host", "gentoobox", "weave", "sync"]))
                self.assertEqual(sync_cmds, [["eix-sync"]])
                sync_cmds.clear()
                with self.assertRaises(SystemExit):
                    _quiet(packages.cmd_weave, ctx, cli.parse_cli_args(p_cli, ["--host", "gentoobox", "weave", "sync", "../evil"]))
                self.assertEqual(sync_cmds, [])
                with self.assertRaises(SystemExit):
                    _quiet(packages.cmd_weave, ctx, cli.parse_cli_args(p_cli, ["--host", "gentoobox", "weave", "profile", "locez"]))

            # 6. Portage frontend selection ([portage].frontend = auto | mortis | emerge) for weave & doctor verify --weave
            self.assertTrue(any(s == "ERROR" for s, _ in grimoire.lint_unified_manifest({"host": {"arch": "amd64"}, "portage": {"frontend": "invalid"}})))
            self.assertEqual(grimoire.lint_unified_manifest({"host": {"arch": "amd64"}, "portage": {"frontend": "mortis"}}), [])
            gspec = system.resolve_host(ctx, "gentoobox")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LOCEZOS_PORTAGE_FRONTEND", None)
                with mock.patch.object(portage.shutil, "which", side_effect=lambda b: "/usr/bin/mortis" if b == "mortis" else "/usr/bin/emerge"):
                    self.assertEqual(portage.resolve_frontend(gspec), "mortis")
                with mock.patch.object(portage.shutil, "which", side_effect=lambda b: "/usr/bin/emerge" if b == "emerge" else None):
                    self.assertEqual(portage.resolve_frontend(gspec), "emerge")
                (ghdir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n[portage]\nfrontend = "emerge"\n', encoding="utf-8")
                with mock.patch.object(portage.shutil, "which", return_value="/usr/bin/mortis"):
                    self.assertEqual(portage.resolve_frontend(gspec), "emerge")
                (ghdir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n[portage]\nfrontend = "mortis"\n', encoding="utf-8")
                with mock.patch.object(portage.shutil, "which", return_value=None), self.assertRaises(SystemExit):
                    _quiet(portage.resolve_frontend, gspec)
                # End-to-end weave & doctor verify --weave dispatch to mortis when present
                m_cmds: list[list[str]] = []
                with (
                    mock.patch.object(portage.shutil, "which", side_effect=lambda b: f"/usr/bin/{b}" if b in ("mortis", "emerge") else None),
                    mock.patch.object(ai.shutil, "which", side_effect=lambda b: f"/usr/bin/{b}" if b in ("mortis", "emerge") else None),
                    mock.patch.object(portage, "apply_portage", return_value=False),
                    mock.patch.object(portage, "autounmask_drift", return_value=[]),
                    mock.patch.object(portage, "preserved_rebuild_atoms", return_value=[]),
                    mock.patch.object(system, "run", side_effect=lambda cmd, **kw: (m_cmds.append(list(cmd)), subprocess.CompletedProcess(cmd, 0, "", ""))[1]),
                ):
                    _quiet(packages.run_weave, ctx, gspec, scope="profile", sync=False, yes=True, dry_run=False)
                    _quiet(packages.run_weave, ctx, gspec, scope="world", sync=False, yes=False, dry_run=True)
                    self.assertEqual(m_cmds[0], ["mortis", "weave", "-v", "--ask=n", "--changed-use", "--noreplace", "@profile"])
                    self.assertEqual(m_cmds[1], ["mortis", "weave", "-pvuDN", "--ask=n", "--with-bdeps=y", "@world"])
                    m_cmds.clear()
                    with mock.patch.object(layers, "inspect_host_state", return_value={"provider": "portage", "package": [], "portage": [], "pacman": [], "etc": [], "etc_hooks": [], "services": [], "eselect": [], "kernel": layers.KernelStatus("NONE", None, None, None)}):
                        vrep = ai.run_verify(ctx, gspec, check_weave=True, strict_lint=False)
                    self.assertTrue(vrep["weave_check"]["ok"])  # type: ignore[index]
                    self.assertEqual(vrep["weave_check"]["frontend"], "mortis")  # type: ignore[index]
                    self.assertEqual(m_cmds, [["mortis", "resolve", "--changed-use", "--noreplace", "@profile"]])


if __name__ == "__main__":
    unittest.main()
