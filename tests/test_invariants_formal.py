"""Executable formal-verification & bounded-model-checking suite for LocezOS invariants.

Encodes all 64 formal invariants specified in `docs/INVARIANTS.md`:
  - 16 baseline-proved invariants (`TestProvedInvariants`)
  - 33 regression & counterexample invariants (`TestCounterexampleInvariants`, covering
    `CE-01`..`CE-23` and Wave-2 regressions `NEW-CE-01`..`NEW-CE-06`)
  - 15 Phase-4 ("Garden Awakening") modern OS invariants (`TestModernOSInvariants`,
    `INV-M1`..`INV-M15`, including open counterexamples `CE-M1`..`CE-M6`).

Completely hermetic: runs in temporary directories with zero mutations to `/etc` or the repo.
"""

from __future__ import annotations

import argparse
import ast
from contextlib import redirect_stdout
import io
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
    amber,
    chrono,
    cli,
    completions,
    config,
    doctor,
    draft,
    fleet,
    hardware,
    init_host,
    layers,
    mix_ops,
    mix_tui,
    mixins,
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
            ns = cli.parse_cli_args(p, ["init", "--host", "newhost", "--portable", "--preset", "minimal"])
            with mock.patch.object(hardware, "probe_hardware", side_effect=AssertionError("must not probe")):
                _quiet(init_host.cmd_init, ctx1, ns)
                _quiet(init_host.cmd_init, ctx2, ns)
            self.assertEqual(
                (ctx1.garden_root / "hosts/newhost/make.conf").read_text(encoding="utf-8"),
                (ctx2.garden_root / "hosts/newhost/make.conf").read_text(encoding="utf-8"),
            )
            self.assertIn('MAKEOPTS="-j2 -l2"', (ctx1.garden_root / "hosts/newhost/make.conf").read_text(encoding="utf-8"))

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
        sub = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction))
        for sp in sub.choices.values():
            h = sp.get_default("handler")
            if h and ":" in h:
                m = h.split(":", 1)[0]
                if m != "cli" and m in graph:
                    graph.setdefault("cli", set()).add(m)
        return graph, func_local, priv_from, priv_attr

    def test_inv_c1_full_import_dag_acyclic(self) -> None:
        graph, _, _, _ = self._scan_pkg_ast()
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
        for name, sp in sub.choices.items():
            h = sp.get_default("handler")
            self.assertTrue(callable(cli.resolve_handler(h)), f"{name} -> {h} not callable")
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
            # 1. Invalid --ssh-port must be rejected
            ns_bad = cli.parse_cli_args(p, ["init", "--host", "badssh", "--portable", "--preset", "minimal", "--ssh-port", "99999"])
            with self.assertRaises(SystemExit):
                _quiet(init_host.cmd_init, ctx, ns_bad)

            # 2. Prefix collision: hosts/web must still be added when hosts/web-01 exists
            ns_web = cli.parse_cli_args(p, ["init", "--host", "web", "--portable", "--preset", "minimal"])
            _quiet(init_host.cmd_init, ctx, ns_web)
            desc_entries = [l.split()[1] for l in (ctx.garden_root / "profiles/profiles.desc").read_text(encoding="utf-8").splitlines() if len(l.split()) >= 2 and not l.startswith("#")]
            self.assertIn("hosts/web", desc_entries)

            # 3. --force --arch arm64 must update profiles.desc arch
            ns_arm = cli.parse_cli_args(p, ["init", "--host", "web-01", "--portable", "--arch", "arm64", "--preset", "minimal", "--force"])
            _quiet(init_host.cmd_init, ctx, ns_arm)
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
            ns = cli.parse_cli_args(p, ["init", "--host", "dstbox", "--from", "srcbox", "--ssh-port", "2222", "--portable"])
            _quiet(init_host.cmd_init, ctx, ns)
            dst_vars = system.build_etc_template_vars(ctx, system.resolve_host(ctx, "dstbox"))
            self.assertEqual(dst_vars["fwd_policy"], "drop")
            self.assertEqual(dst_vars["ssh_port"], "2222")

            ns_self = cli.parse_cli_args(p, ["init", "--host", "srcbox", "--from", "srcbox", "--portable", "--force"])
            _quiet(init_host.cmd_init, ctx, ns_self)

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


def _make_modern_ctx(base: Path, host: str = "box") -> tuple[Context, Path, Path]:
    ctx_base = make_host_ctx(base, host, split=True)
    etc_root = base / "etc"
    etc_root.mkdir(parents=True, exist_ok=True)
    rings_dir = base / "rings"
    manifest = base / "managed-etc.json"
    ctx = Context(ctx_base.framework_root, ctx_base.garden_root, etc_manifest_path=manifest)
    return ctx, etc_root, rings_dir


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


def _init_git_repo(repo_dir: Path) -> tuple[str, str]:
    git = ["git", "-C", str(repo_dir), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "init", "-q"], check=True)
    (repo_dir / "track.txt").write_text("commit-1\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "c1"], check=True)
    rev1 = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    (repo_dir / "track.txt").write_text("commit-2\n", encoding="utf-8")
    subprocess.run([*git, "add", "track.txt"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "c2"], check=True)
    rev2 = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    return rev1, rev2


class TestModernOSInvariants(unittest.TestCase):
    """15 Phase-4 formal invariants (`INV-M1`..`INV-M15`) covering chrono, realm, veil, amber/bouquet, wish & bootstrap."""

    def test_inv_m1_chrono_ring_immutability_and_monotonic_allocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, etc_root, rings_dir = _make_modern_ctx(base)
            etc_src = ctx.garden_root / "hosts/box/etc"
            etc_src.mkdir(parents=True, exist_ok=True)
            for name, content, mode in (("motd", "V1\n", 0o644), ("wg0.conf", "SECRET_CFG\n", 0o600)):
                (etc_src / name).write_text(content, encoding="utf-8")
                (etc_src / name).chmod(mode)
                (etc_root / name).write_text(content, encoding="utf-8")
                (etc_root / name).chmod(mode)

            spec = system.resolve_host(ctx, "box")
            r1 = chrono.record_ring(ctx, spec, rings_dir=rings_dir, etc_root=etc_root, note="first", sudo=False)
            self.assertEqual(r1["id"], 1)
            r1_path = rings_dir / "ring-0001.json"
            r1_bytes = r1_path.read_bytes()
            wg_sha = r1["etc_snapshot"]["wg0.conf"]["sha256"]
            self.assertEqual(stat.S_IMODE((rings_dir / "blobs" / wg_sha).stat().st_mode), 0o600)

            (etc_src / "motd").write_text("V2\n", encoding="utf-8")
            (etc_root / "motd").write_text("V2\n", encoding="utf-8")
            r2 = chrono.record_ring(ctx, spec, rings_dir=rings_dir, etc_root=etc_root, sudo=False)
            self.assertEqual(r2["id"], 2)
            self.assertEqual(r1_path.read_bytes(), r1_bytes, "Ring #1 must remain immutable after recording Ring #2")

            # Rewind to Ring #1 then record again -> monotonic ID 3, Ring #1 & #2 untouched
            r2_bytes = (rings_dir / "ring-0002.json").read_bytes()
            chrono.rewind_to_ring(ctx, 1, rings_dir=rings_dir, etc_root=etc_root, sudo=False)
            self.assertEqual(chrono.current_ring_id(rings_dir), 1)
            r3 = chrono.record_ring(ctx, spec, rings_dir=rings_dir, etc_root=etc_root, sudo=False)
            self.assertEqual(r3["id"], 3)
            self.assertEqual(r1_path.read_bytes(), r1_bytes)
            self.assertEqual((rings_dir / "ring-0002.json").read_bytes(), r2_bytes)

            # awaken --dry-run must perform zero mutations
            snap_rings = _snapshot_tree(rings_dir)
            snap_etc = _snapshot_tree(etc_root)
            ns = argparse.Namespace(host="box", dry_run=True, bloom_only=True, world=False, sync=False, yes=False, json=False, note=None, rings_dir=str(rings_dir), etc_root=str(etc_root))
            _quiet(chrono.cmd_awaken, ctx, ns)
            self.assertEqual(_snapshot_tree(rings_dir), snap_rings)
            self.assertEqual(_snapshot_tree(etc_root), snap_etc)

    def test_inv_m2_chrono_rewind_containment_sha256_and_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, etc_root, rings_dir = _make_modern_ctx(base)
            etc_src = ctx.garden_root / "hosts/box/etc"
            etc_src.mkdir(parents=True, exist_ok=True)
            for name, text, mode in (("a.conf", "V1\n", 0o644), ("sec.conf", "S1\n", 0o600)):
                (etc_src / name).write_text(text, encoding="utf-8")
                (etc_src / name).chmod(mode)
                (etc_root / name).write_text(text, encoding="utf-8")
                (etc_root / name).chmod(mode)
            r1 = chrono.record_ring(ctx, system.resolve_host(ctx, "box"), rings_dir=rings_dir, etc_root=etc_root, sudo=False)

            # Ring #2 modifies a.conf and adds b.conf (untouched) & c.conf (later hand-edited)
            (etc_src / "a.conf").write_text("V2\n", encoding="utf-8")
            (etc_root / "a.conf").write_text("V2\n", encoding="utf-8")
            for name, text in (("b.conf", "B2\n"), ("c.conf", "C2\n")):
                (etc_src / name).write_text(text, encoding="utf-8")
                (etc_root / name).write_text(text, encoding="utf-8")
                (etc_root / name).chmod(0o644)
            chrono.record_ring(ctx, system.resolve_host(ctx, "box"), rings_dir=rings_dir, etc_root=etc_root, sudo=False)

            # Unmanaged file, hand-edited c.conf, and in-root symlink at a.conf -> unmanaged.conf
            (etc_root / "unmanaged.conf").write_text("UNMANAGED\n", encoding="utf-8")
            (etc_root / "c.conf").write_text("C2_HAND_EDITED\n", encoding="utf-8")
            (etc_root / "a.conf").unlink()
            (etc_root / "a.conf").symlink_to(etc_root / "unmanaged.conf")

            # Adversarial rewind failures MUST leave etc_root and current untouched
            outside = base / "outside"
            outside.mkdir()
            (etc_root / "esc_dir").symlink_to(outside)
            valid_sha = r1["etc_snapshot"]["a.conf"]["sha256"]
            bad_snaps = [
                {"../escape.conf": {"sha256": valid_sha, "mode": 0o644}},
                {"/etc/passwd": {"sha256": valid_sha, "mode": 0o644}},
                {"esc_dir/pwn.conf": {"sha256": valid_sha, "mode": 0o644}},
                {"a.conf": {"sha256": "0" * 64, "mode": 0o644}},  # missing blob
                {"a.conf": {"sha256": valid_sha, "mode": True}},  # bool mode
                {"a.conf": {"sha256": "../evil", "mode": 0o644}},  # bad sha format
            ]
            before_etc = _snapshot_tree(etc_root)
            for idx, bsnap in enumerate(bad_snaps, 10):
                (rings_dir / f"ring-{idx:04d}.json").write_text(json.dumps({"id": idx, "etc_snapshot": bsnap}), encoding="utf-8")
                with self.assertRaises(ValueError, msg=f"bad snapshot {bsnap!r} must be rejected"):
                    chrono.rewind_to_ring(ctx, idx, rings_dir=rings_dir, etc_root=etc_root, sudo=False)
                self.assertEqual(_snapshot_tree(etc_root), before_etc)
                self.assertEqual(chrono.current_ring_id(rings_dir), 2)
                (rings_dir / f"ring-{idx:04d}.json").unlink()

            # Tampered blob (1 byte flipped) -> rejected with zero partial writes
            blob_p = rings_dir / "blobs" / valid_sha
            orig_blob = blob_p.read_bytes()
            blob_p.write_bytes(b"TAMPERED\n")
            try:
                with self.assertRaises(ValueError):
                    chrono.rewind_to_ring(ctx, 1, rings_dir=rings_dir, etc_root=etc_root, sudo=False)
                self.assertEqual(chrono.current_ring_id(rings_dir), 2)
                self.assertEqual((etc_root / "unmanaged.conf").read_text(encoding="utf-8"), "UNMANAGED\n")
            finally:
                blob_p.write_bytes(orig_blob)

            # Existing directory conflict -> rejected before any write
            (etc_root / "dir_conflict").mkdir()
            (rings_dir / "ring-0099.json").write_text(
                json.dumps({"id": 99, "etc_snapshot": {"dir_conflict": {"sha256": valid_sha, "mode": 0o644}}}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                chrono.rewind_to_ring(ctx, 99, rings_dir=rings_dir, etc_root=etc_root, sudo=False)
            (rings_dir / "ring-0099.json").unlink()

            # Valid rewind to Ring #1
            res = chrono.rewind_to_ring(ctx, 1, rings_dir=rings_dir, etc_root=etc_root, sudo=False)
            self.assertFalse((etc_root / "a.conf").is_symlink())
            self.assertEqual((etc_root / "a.conf").read_text(encoding="utf-8"), "V1\n")
            self.assertEqual((etc_root / "unmanaged.conf").read_text(encoding="utf-8"), "UNMANAGED\n")
            self.assertEqual(stat.S_IMODE((etc_root / "sec.conf").stat().st_mode), 0o600)
            self.assertFalse((etc_root / "b.conf").exists())
            self.assertEqual((etc_root / "c.conf").read_text(encoding="utf-8"), "C2_HAND_EDITED\n")
            self.assertIn("c.conf", res["kept_modified"])
            self.assertEqual(chrono.current_ring_id(rings_dir), 1)

            # Idempotent second rewind
            res2 = chrono.rewind_to_ring(ctx, 1, rings_dir=rings_dir, etc_root=etc_root, sudo=False)
            self.assertEqual(res2["restored"], [])
            self.assertEqual(res2["removed"], [])

    def test_inv_m3_chrono_prune_safety_and_corrupt_ring_diff_totality(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, etc_root, rings_dir = _make_modern_ctx(base)
            etc_src = ctx.garden_root / "hosts/box/etc"
            etc_src.mkdir(parents=True, exist_ok=True)
            for ver in ("V1\n", "V2\n", "V1\n"):
                (etc_src / "a.conf").write_text(ver, encoding="utf-8")
                (etc_root / "a.conf").write_text(ver, encoding="utf-8")
                (etc_root / "a.conf").chmod(0o644)
                chrono.record_ring(ctx, system.resolve_host(ctx, "box"), rings_dir=rings_dir, etc_root=etc_root, sudo=False)

            for bad_keep in (0, -1, True, False):
                with self.assertRaises(ValueError):
                    chrono.prune_rings(rings_dir, keep=bad_keep, sudo=False)

            # Rewind to Ring #1 and prune with keep=1: MUST preserve active Ring #1 and its live blob
            chrono.rewind_to_ring(ctx, 1, rings_dir=rings_dir, etc_root=etc_root, sudo=False)
            res = chrono.prune_rings(rings_dir, keep=1, sudo=False)
            self.assertEqual(res["kept_rings"], [1])
            self.assertEqual(res["removed_rings"], [2, 3])
            r1 = chrono.load_ring(1, rings_dir=rings_dir)
            live_sha = r1["etc_snapshot"]["a.conf"]["sha256"]
            self.assertTrue((rings_dir / "blobs" / live_sha).is_file())
            self.assertEqual(chrono._sha256_bytes((rings_dir / "blobs" / live_sha).read_bytes()), live_sha)
            self.assertNotIn(live_sha, res["removed_blobs"])

            # CE-M5: corrupted ring JSON with non-dict etc_snapshot/services must raise ValueError (not TypeError/AttributeError)
            (rings_dir / "ring-0009.json").write_text('{"id": 9, "etc_snapshot": 123, "services": "bad"}\n', encoding="utf-8")
            with self.assertRaises(ValueError, msg="CE-M5: diff_rings must reject non-dict etc_snapshot/services with ValueError"):
                chrono.diff_rings(9, 1, rings_dir=rings_dir)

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
            {"storage": {"btrfs_snapshots": "zfs"}},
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
            ctx, etc_root, _ = _make_modern_ctx(base)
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
                    realm._install_file(etc_root / "sudoers.d/90-locezos-alice", b"alice ALL=(ALL:ALL) ALL\n", 0o440, validate_sudoers=True)
            self.assertEqual(calls, [])

            # visudo -cf fails -> ValueError, install never called
            def _fail_visudo(cmd, **kw):
                calls.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="syntax error")

            with mock.patch.object(shutil, "which", return_value="/usr/sbin/visudo"), mock.patch.object(system, "run", side_effect=_fail_visudo):
                with self.assertRaises(ValueError):
                    realm._install_file(etc_root / "sudoers.d/90-locezos-alice", b"BAD\n", 0o440, validate_sudoers=True)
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

            # CE-M4b: plan_realm must not emit UPDATE onto an existing directory target
            (etc_root / "hostname").mkdir(parents=True)
            spec = system.resolve_host(ctx, "box")
            try:
                acts = realm.plan_realm(ctx, spec, etc_root=etc_root, passwd_entries={"alice": {"home": str(base / "h/a"), "shell": "/bin/sh", "groups": ()}, "bob": {"home": str(base / "h/b"), "shell": "/bin/sh", "groups": ()}, "carol": {"home": str(base / "h/c"), "shell": "/bin/sh", "groups": ()}})
            except ValueError:
                acts = []
            self.assertFalse(
                any(a["kind"] == "etc" and a.get("action") in ("NEW", "UPDATE") and Path(str(a["dst"])).is_dir() for a in acts),
                "CE-M4b: plan_realm must not emit NEW/UPDATE onto an existing directory target",
            )

    def test_inv_m6_realm_storage_services_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx, _, _ = _make_modern_ctx(Path(tmp))
            (ctx.framework_root / "profiles/mixins/base/services").write_text("fstrim.timer\n", encoding="utf-8")
            ht = ctx.garden_root / "hosts/box/host.toml"
            ht.write_text('[storage]\ntrim = false\nbtrfs_snapshots = "snapper"\n', encoding="utf-8")
            spec = system.resolve_host(ctx, "box")
            entries = dict(layers._service_entries(spec, is_user=False))
            self.assertTrue(entries["fstrim.timer"], "[storage].trim=false must override base mixin fstrim.timer")
            self.assertFalse(entries["snapper-timeline.timer"])
            self.assertFalse(entries["snapper-cleanup.timer"])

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
            ctx, _, _ = _make_modern_ctx(base)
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
            ctx, _, _ = _make_modern_ctx(base)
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

    def test_inv_m9_amber_lock_determinism_roundtrip_and_tamper_totality(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, _, _ = _make_modern_ctx(base, host="web.01")
            repos_root = base / "repos"
            (repos_root / "gentoo/metadata").mkdir(parents=True)
            (repos_root / "gentoo/metadata/timestamp.chk").write_text("Wed, 01 Jan 2026 00:00:00 +0000\n", encoding="utf-8")

            l1 = amber.build_amber_lock(ctx, portage_repos_root=repos_root)
            l2 = amber.build_amber_lock(ctx, portage_repos_root=repos_root)
            self.assertEqual(l1, l2)
            txt = amber.serialize_amber_lock(l1)
            self.assertEqual(tomllib.loads(txt), l1)

            lp = amber.default_lock_path(ctx)
            lp.write_text(txt, encoding="utf-8")
            self.assertEqual(amber.check_amber_lock(ctx, lp, portage_repos_root=repos_root), [])

            # Single-byte mutation detected
            (ctx.garden_root / "hosts/web.01/services").write_text("sshd.service\n", encoding="utf-8")
            drifts = amber.check_amber_lock(ctx, lp, portage_repos_root=repos_root)
            self.assertTrue(any(d["scope"] == "hosts" and d["key"] == "web.01.digest" for d in drifts))

            # CE-M3a: boolean schema_version = true must NOT bypass schema_version == 1
            bool_lp = base / "bool.lock"
            bool_lp.write_text("schema_version = true\n", encoding="utf-8")
            with self.assertRaises(ValueError, msg="CE-M3a: schema_version = true must be rejected"):
                amber.check_amber_lock(ctx, bool_lp, portage_repos_root=repos_root)

            # CE-M3b: malformed non-table top-level fields must raise ValueError (not AttributeError/TypeError)
            bad_lp = base / "bad.lock"
            bad_lp.write_text('schema_version = 1\nlocezos = "bad"\nhosts = 123\n', encoding="utf-8")
            with self.assertRaises(ValueError, msg="CE-M3b: check_amber_lock must raise ValueError on non-table fields"):
                amber.check_amber_lock(ctx, bad_lp, portage_repos_root=repos_root)
            with self.assertRaises(ValueError, msg="CE-M3b: sync_amber_lock must raise ValueError on non-table fields"):
                amber.sync_amber_lock(ctx, bad_lp, dry_run=True)

    def test_inv_m10_amber_sync_dirty_tree_and_git_injection_safety(self) -> None:
        if not shutil.which("git"):
            self.skipTest("git unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, _, _ = _make_modern_ctx(base)
            fw_r1, fw_r2 = _init_git_repo(ctx.framework_root)
            gd_r1, gd_r2 = _init_git_repo(ctx.garden_root)
            lp = base / "locezos.lock"

            # Non-hex / git option injection revs rejected with ValueError
            for bad_rev in ("--orphan", "-flag", "HEAD;id", "abc123", f"{fw_r1}\n--orphan"):
                lp.write_text(f'schema_version = 1\n[locezos]\nrev = "{bad_rev.replace(chr(10), "\\n")}"\n', encoding="utf-8")
                with self.assertRaises(ValueError, msg=f"bad_rev {bad_rev!r} must be rejected"):
                    amber.sync_amber_lock(ctx, lp, dry_run=True)

            # Atomic preflight: dirty garden prevents locezos checkout too
            lp.write_text(f'schema_version = 1\n[locezos]\nrev = "{fw_r1}"\n[garden]\nrev = "{gd_r1}"\n', encoding="utf-8")
            (ctx.garden_root / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                amber.sync_amber_lock(ctx, lp, dry_run=False, force=False)
            self.assertEqual((system.git_out(ctx.framework_root, "rev-parse", "HEAD") or "").strip(), fw_r2)
            self.assertEqual((system.git_out(ctx.garden_root, "rev-parse", "HEAD") or "").strip(), gd_r2)

            # Clean tree: dry_run makes zero changes, apply checks out locked commits, second run is up_to_date
            (ctx.garden_root / "dirty.txt").unlink()
            dry = amber.sync_amber_lock(ctx, lp, dry_run=True)
            self.assertTrue(all(r["action"] == "would_checkout" for r in dry))
            self.assertEqual((system.git_out(ctx.framework_root, "rev-parse", "HEAD") or "").strip(), fw_r2)
            applied = amber.sync_amber_lock(ctx, lp, dry_run=False)
            self.assertTrue(all(r["action"] == "checked_out" for r in applied))
            self.assertEqual((system.git_out(ctx.framework_root, "rev-parse", "HEAD") or "").strip(), fw_r1)
            self.assertEqual((system.git_out(ctx.garden_root, "rev-parse", "HEAD") or "").strip(), gd_r1)
            again = amber.sync_amber_lock(ctx, lp, dry_run=False)
            self.assertTrue(all(r["action"] == "up_to_date" for r in again))

    def test_inv_m11_bouquet_privacy_sanitization_and_zero_partial_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, _, _ = _make_modern_ctx(base)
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
            amber.export_bouquet(ctx, spec, out_dir, include_lock=False)
            amber.export_bouquet(ctx, spec, out_tar, include_lock=False)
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
                            amber.export_bouquet(ctx, spec, dest, include_lock=False)
                        self.assertFalse(dest.exists(), f"Zero partial output violated for {dest}")
                finally:
                    if rel.endswith("safe.conf"):
                        target_f.write_text("OK=1\n", encoding="utf-8")
                    else:
                        target_f.unlink(missing_ok=True)

    def test_inv_m12_wish_toml_escaping_and_realm_lint_compliance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx, _, _ = _make_modern_ctx(Path(tmp))
            d = wish.WishDraft.create(ctx, host_name="starlight", preset="workstation", arch="amd64", portable=True, probe=False, detect_env=False)
            self.assertTrue(d.set_field("username", "luna")[0])
            self.assertTrue(d.set_field("ssh_port", "2222")[0])
            self.assertTrue(d.set_field("ssh_pubkey", 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKey "quoted" \\slash')[0])
            self.assertEqual(d.validate(), [])
            rendered = wish.render_host_toml(d)
            parsed = tomllib.loads(rendered)
            self.assertEqual(parsed["system"]["kernel"], "uki")
            self.assertEqual(parsed["network"]["ssh_port"], 2222)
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
            ctx, _, _ = _make_modern_ctx(Path(tmp))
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

    def test_inv_m15_phase4_closure_28_modules_30_cmds_24_mixins_6_presets(self) -> None:
        # 1. Exactly 28 Python modules with acyclic DAG and zero encapsulation violations
        py_mods = sorted(p.stem for p in config.PACKAGE_ROOT.glob("*.py"))
        self.assertEqual(len(py_mods), 28, f"Expected 28 modules, got {len(py_mods)}: {py_mods}")
        t_proved = TestProvedInvariants()
        graph, func_local, priv_from, priv_attr = t_proved._scan_pkg_ast()
        self.assertEqual(len(graph), 28)
        self.assertEqual((func_local, priv_from, priv_attr), ([], [], []))

        # 2. Exactly 30 CLI subcommands resolving to callable handlers & dynamic completions for all 7 new commands
        p = cli.build_parser()
        sub = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction))
        self.assertEqual(len(sub.choices), 30)
        for new_cmd in ("awaken", "rings", "rewind", "veil", "amber", "bouquet", "wish"):
            self.assertIn(new_cmd, sub.choices)
            self.assertTrue(callable(cli.resolve_handler(sub.choices[new_cmd].get_default("handler"))))
        bloom_targets = [v for v, _ in completions.compute_completions(["bloom"], "")]
        self.assertIn("realm", bloom_targets)
        self.assertIn("veil", bloom_targets)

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
                ns = cli.parse_cli_args(p, ["init", "--host", f"h-{pname}", "--portable", "--arch", "amd64", "--preset", pname, "--with-overlays"])
                _quiet(init_host.cmd_init, gctx, ns)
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


if __name__ == "__main__":
    unittest.main()
