"""Property-based tests for deploy SSH helpers, system.run, doctor, fleet safety & AST DAG guard.

Covers historical bugs: B13, B14, B21, B22, B23, B24, B25, B33, B48, B52, B73, B76.
"""

from __future__ import annotations

import ast
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from locezos import cli, config, deploy, doctor, fleet, packages, portage, system
from locezos.context import Context

from helpers import make_host_ctx
from prop_engine import (
    booleans,
    lists,
    property_test,
    sampled_from,
)
from prop_strategies import (
    st_git_porcelain_v2,
    st_ident,
    st_ssh_opts_case,
    st_ssh_target,
)


def _examples(default: int) -> int:
    raw = os.environ.get("LOCEZOS_PROP_EXAMPLES", "").strip()
    return max(1, int(raw)) if raw.isdigit() and int(raw) > 0 else default


class TestPropDeployDoctorAndFleet(unittest.TestCase):
    """P6.1–P6.4: Deploy SSH opts/scripts, sudo/flush/sync, doctor/fleet resilience & AST DAG."""

    @property_test(
        examples=_examples(50),
        target_case=st_ssh_target(),
        opts_case=st_ssh_opts_case(),
    )
    def test_p6_1_deploy_ssh_opts_targets_and_scripts(
        self,
        target_case: tuple[str | None, str, str],
        opts_case: tuple[int, bool, bool, bool],
    ) -> None:
        """Covers B21, B22, B23, B25, B33."""
        exp_user, exp_host, target = target_case
        self.assertEqual(deploy.ssh_target_host(target), exp_host)
        self.assertEqual(deploy.ssh_target_user(target), exp_user if exp_user is not None else "root")

        port, accept_new, ephemeral, tty = opts_case
        opts = deploy.ssh_opts(port, accept_new=accept_new, ephemeral=ephemeral, tty=tty)

        # Port & SSH keepalive always present (B33)
        self.assertIn(str(port), opts)
        self.assertIn("ConnectTimeout=10", opts)
        self.assertIn("ServerAliveInterval=30", opts)
        self.assertIn("ServerAliveCountMax=6", opts)

        # tty vs BatchMode=yes strictly mutually exclusive
        self.assertEqual("-t" in opts, tty)
        self.assertEqual("BatchMode=yes" in opts, not tty)

        # ephemeral ALWAYS takes precedence over accept_new (B22)
        if ephemeral:
            self.assertIn("UserKnownHostsFile=/dev/null", opts)
            self.assertIn("StrictHostKeyChecking=no", opts)
            self.assertNotIn("StrictHostKeyChecking=accept-new", opts)
        elif accept_new:
            self.assertIn("StrictHostKeyChecking=accept-new", opts)
            self.assertNotIn("StrictHostKeyChecking=no", opts)
        else:
            self.assertNotIn("StrictHostKeyChecking=accept-new", opts)
            self.assertNotIn("StrictHostKeyChecking=no", opts)

    def test_p6_1b_deploy_scripts_syntax_and_reinstall_contracts(self) -> None:
        """Covers B21, B23, B33 (static shell & script contracts)."""
        for script in sorted(config.SCRIPTS_DIR.glob("*.sh")):
            subprocess.run(["sh", "-n", str(script)], check=True)
        reinstall_txt = (config.SCRIPTS_DIR / "reinstall.sh").read_text(encoding="utf-8")
        self.assertIn("set -eu", reinstall_txt)
        self.assertIn("--username", reinstall_txt)
        weave_txt = (config.SCRIPTS_DIR / "weave_tmux.sh").read_text(encoding="utf-8")
        self.assertIn("exit 127", weave_txt)
        self.assertIn("exit 75", weave_txt)

    @property_test(
        examples=_examples(40),
        cmd=lists(st_ident(), min_size=1, max_size=4),
        sudo=booleans(),
        euid=sampled_from((0, 1000)),
        capture=booleans(),
        has_eix_sync=booleans(),
        dry_run=booleans(),
    )
    def test_p6_2_run_flush_root_sudo_elision_and_weave_sync(
        self,
        cmd: list[str],
        sudo: bool,
        euid: int,
        capture: bool,
        has_eix_sync: bool,
        dry_run: bool,
    ) -> None:
        """Covers B13, B14, B24."""
        events: list[str] = []
        captured_cmds: list[list[str]] = []

        class _TrackingOut(io.StringIO):
            def flush(self) -> None:
                events.append("flush")
                super().flush()

        def _fake_subproc(full_cmd, **_kw):
            events.append("run")
            captured_cmds.append(list(full_cmd))
            return subprocess.CompletedProcess(full_cmd, 0, "", "")

        out = _TrackingOut()
        with (
            mock.patch("os.geteuid", return_value=euid),
            mock.patch("subprocess.run", side_effect=_fake_subproc),
            contextlib.redirect_stdout(out),
        ):
            system.run(cmd, sudo=sudo, capture=capture)

        # B24: sudo elided when euid == 0
        expected_cmd = ["sudo", *cmd] if (sudo and euid != 0) else list(cmd)
        self.assertEqual(captured_cmds, [expected_cmd])
        # B13: stdout flushed BEFORE subprocess.run whenever not capturing
        if not capture:
            self.assertEqual(events, ["flush", "run"])
        else:
            self.assertEqual(events, ["run"])

        # B14: weave --sync prefers eix-sync when installed, else emerge --sync
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "mybox", arch="amd64")
            spec = system.resolve_host(ctx, "mybox")
            weave_cmds: list[list[str]] = []
            wbuf = io.StringIO()
            with (
                mock.patch("shutil.which", side_effect=lambda b: "/usr/bin/eix-sync" if (b == "eix-sync" and has_eix_sync) else None),
                mock.patch.object(portage, "apply_portage", return_value=False),
                mock.patch.object(portage, "autounmask_drift", return_value=[]),
                mock.patch.object(portage, "preserved_rebuild_atoms", return_value=[]),
                mock.patch.object(system, "run", side_effect=lambda c, **_kw: weave_cmds.append(list(c)) or subprocess.CompletedProcess(c, 0, "", "")),
                contextlib.redirect_stdout(wbuf),
            ):
                packages.run_weave(ctx, spec, scope="profile", sync=True, yes=True, dry_run=dry_run)

            expected_sync = ["eix-sync"] if has_eix_sync else ["emerge", "--sync"]
            if dry_run:
                self.assertIn(" ".join(expected_sync), wbuf.getvalue())
            else:
                self.assertEqual(weave_cmds[0], expected_sync)

    @property_test(
        examples=_examples(35),
        git_case=st_git_porcelain_v2(),
        is_root=booleans(),
        is_tty=booleans(),
        dry_run=booleans(),
    )
    def test_p6_3_doctor_git_v2_cfg_protect_and_fleet_safety(
        self,
        git_case: tuple[str, int, int, int],
        is_root: bool,
        is_tty: bool,
        dry_run: bool,
    ) -> None:
        """Covers B48, B52, B73, B76."""
        raw_git, exp_dirty, exp_ahead, exp_behind = git_case
        self.assertEqual(doctor._parse_git_porcelain_v2(raw_git), (exp_dirty, exp_ahead, exp_behind))

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # B48: scan_cfg_protect must never crash on unreadable subdirectories
            etc = base / "etc"
            secret = etc / "private"
            secret.mkdir(parents=True)
            (etc / "._cfg0000_hosts").write_text("ok\n", encoding="utf-8")
            (secret / "._cfg0001_hidden").write_text("hidden\n", encoding="utf-8")
            try:
                secret.chmod(0o000)
                found = [p.as_posix() for p in system.scan_cfg_protect(etc)]
                self.assertIn("._cfg0000_hosts", found)
            finally:
                secret.chmod(0o755)

            # B52: _pull_git_repo skips git pull whenever working tree is dirty
            fake_repo = base / "repo"
            (fake_repo / ".git").mkdir(parents=True)
            git_calls: list[list[str]] = []

            def _fake_git(cmd, **_kw):
                git_calls.append(list(cmd))
                if "status" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, " M dirty.py\n", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with (
                mock.patch("shutil.which", return_value="/usr/bin/git"),
                mock.patch.object(system, "run", side_effect=_fake_git),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                changed = fleet._pull_git_repo("demo", fake_repo, dry_run=False)
            self.assertFalse(changed)
            self.assertFalse(any("pull" in c for c in git_calls))

            # B73: _probe_fleet_host & _run_fleet_action catch exceptions cleanly per host
            ctx = make_host_ctx(base, "alpha", arch="amd64", split=True)
            fh_remote = fleet.FleetHost(name="beta", ssh="root@beta", port=22, alias="locezos", local=False)
            with mock.patch.object(system, "run", side_effect=OSError("ssh missing")):
                res = fleet._probe_fleet_host(ctx, fh_remote)
                self.assertFalse(res["reachable"])
                self.assertIn("ssh missing", res["error"])
                hname, rc, out = fleet._run_fleet_action(ctx, fh_remote, "bloom", dry_run=True)
                self.assertEqual((hname, rc), ("beta", 1))
                self.assertIn("ssh missing", out)

            # B76: local non-root TTY mutating action runs foreground interactive=True before pool
            (ctx.garden_root / "garden.toml").write_text(
                '[hosts.alpha]\nlocal = true\n\n[hosts.beta]\nssh = "root@beta"\n',
                encoding="utf-8",
            )
            recorded_interactive: list[tuple[str, bool]] = []

            def _fake_action(_ctx, fh, _subcmd, *, dry_run=False, interactive=False, no_bloom=False):
                recorded_interactive.append((fh.name, interactive))
                return fh.name, 0, ""

            parser = cli.build_parser()
            args = parser.parse_args(["garden", "bloom", *(["--dry-run"] if dry_run else [])])
            with (
                mock.patch("os.geteuid", return_value=0 if is_root else 1000),
                mock.patch("sys.stdin.isatty", return_value=is_tty),
                mock.patch.object(fleet, "_run_fleet_action", side_effect=_fake_action),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                fleet.cmd_garden(ctx, args)

            by_host = dict(recorded_interactive)
            expect_fg = (not dry_run) and (not is_root) and is_tty
            self.assertEqual(by_host["alpha"], expect_fg)
            self.assertFalse(by_host["beta"])
            if expect_fg:
                self.assertEqual(recorded_interactive[0], ("alpha", True))

    def test_p6_4_ast_dag_and_no_cross_module_privates(self) -> None:
        """Covers B73: architectural acyclic DAG & encapsulation invariant across all src/locezos modules."""
        pkg_dir = config.PACKAGE_ROOT
        graph: dict[str, set[str]] = {}
        local_imports: list[str] = []
        private_calls: list[str] = []

        for py_file in sorted(pkg_dir.glob("*.py")):
            mod = py_file.stem
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            deps: set[str] = set()
            aliases: set[str] = set()
            for node in tree.body:
                if isinstance(node, ast.ImportFrom) and node.level == 1:
                    if node.module:
                        deps.add(node.module)
                    else:
                        for alias in node.names:
                            deps.add(alias.name)
                            aliases.add(alias.asname or alias.name)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for inner in ast.walk(node):
                        if isinstance(inner, ast.ImportFrom) and inner.level == 1:
                            local_imports.append(f"{mod}.{node.name}:{inner.lineno}")
                elif (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id in aliases
                    and node.attr.startswith("_")
                ):
                    private_calls.append(f"{mod}:{node.lineno} -> {node.value.id}.{node.attr}")
            graph[mod] = deps

        self.assertEqual(local_imports, [], f"Function-local relative imports: {local_imports}")
        self.assertEqual(private_calls, [], f"Cross-module private calls: {private_calls}")

        color: dict[str, int] = {}

        def _dfs(node: str, trail: list[str]) -> None:
            color[node] = 1
            for dep in sorted(graph.get(node, ())):
                if dep not in graph:
                    continue
                if color.get(dep) == 1:
                    self.fail(f"Import cycle: {' -> '.join([*trail, dep])}")
                if color.get(dep, 0) == 0:
                    _dfs(dep, [*trail, dep])
            color[node] = 2

        for m in sorted(graph):
            if color.get(m, 0) == 0:
                _dfs(m, [m])


if __name__ == "__main__":
    unittest.main()
