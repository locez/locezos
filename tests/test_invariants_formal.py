"""Executable formal-verification & bounded-model-checking suite for LocezOS invariants.

Encodes all 49 formal invariants specified in `docs/INVARIANTS.md`:
  - 16 baseline-proved invariants (`TestProvedInvariants`)
  - 33 regression & counterexample invariants (`TestCounterexampleInvariants`, covering
    `CE-01`..`CE-23` and Wave-2 regressions `NEW-CE-01`..`NEW-CE-06`).

Completely hermetic: runs in temporary directories with zero mutations to `/etc` or the repo.
"""

from __future__ import annotations

import argparse
import ast
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from locezos import (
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
    system,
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


if __name__ == "__main__":
    unittest.main()
