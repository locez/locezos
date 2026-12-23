"""Comprehensive hermetic tests for full add-and-delete convergence across Portage, /etc+realm, systemd & Veil."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from helpers import make_temp_repo
from locezos import grimoire, kernel, layers, packages, portage, realm, system, veil
from locezos.context import Context

_ED25519_MANUAL_TOP = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIManualTopKey1234567890 manual@top"
_ED25519_MANUAL_BOT = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIManualBotKey9876543210 manual@bot"
_ED25519_MANAGED = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIManagedKey123456789012 alice@managed"
_FAKE_AGE_PUB = "age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p"
_FAKE_AGE_SEC = "AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQTESTKEY"


@contextlib.contextmanager
def _with_umask(mask: int):
    old = os.umask(mask)
    try:
        yield
    finally:
        os.umask(old)


def _quiet(fn, *args, **kwargs):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        res = fn(*args, **kwargs)
    return res, buf.getvalue()


def _make_convergence_env(base: Path, host: str = "starlight", *, unified: bool = True) -> tuple[Context, Path, Path, Path]:
    """Create a hermetic single-repo LocezOS fixture with isolated portage, /etc, state & /run/secrets."""
    repo = make_temp_repo(base / "locezos")
    (repo / "metadata").mkdir(parents=True, exist_ok=True)
    (repo / "metadata" / "layout.conf").write_text(
        "masters = gentoo\nprofile-formats = portage-2 profile-set\n",
        encoding="utf-8",
    )
    (repo / "profiles" / "mixins" / "tailscale" / "services").write_text("tailscaled.service\n", encoding="utf-8")
    (repo / "profiles" / "mixins" / "tsshd" / "services").write_text("tsshd.service\n", encoding="utf-8")
    (repo / "hosts" / "common" / "repos.conf").mkdir(parents=True, exist_ok=True)
    (repo / "hosts" / "common" / "repos.conf" / "locezos.conf").write_text(
        f"[locezos]\nlocation = {base / 'repos' / 'locezos'}\nauto-sync = no\n",
        encoding="utf-8",
    )
    hdir = repo / "hosts" / host
    hdir.mkdir(parents=True, exist_ok=True)
    if not unified:
        pdir = repo / "profiles" / "hosts" / host
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\n../../mixins/base\n", encoding="utf-8")
        (repo / "profiles" / "profiles.desc").write_text(f"amd64 hosts/{host} exp\n", encoding="utf-8")
    etc_root = base / "etc_live"
    etc_root.mkdir(parents=True, exist_ok=True)
    run_secrets = base / "run_secrets"
    ctx = Context(
        repo,
        repo,
        portage_dst=base / "etc" / "portage",
        repo_dst=base / "repos" / "locezos",
        etc_manifest_path=base / "state" / "managed-etc.json",
    )
    return ctx, hdir, etc_root, run_secrets


def _make_hermetic_portage_run(portage_dst: Path):
    """Execute real rsync/mkdir/ln/rm/rmdir non-root by stripping --chown and faking getuto."""
    def _run(cmd: list[str], *, sudo: bool = False, check: bool = True, capture: bool = False, stdin_text: str | None = None):
        del sudo
        if cmd[0] == "getuto":
            (portage_dst / "gnupg").mkdir(parents=True, exist_ok=True)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        clean = [a for a in cmd if not a.startswith("--chown=")]
        if clean[0] == "ln":
            Path(clean[-1]).parent.mkdir(parents=True, exist_ok=True)
        return subprocess.run(clean, check=check, text=True, capture_output=True, input=stdin_text)

    return _run


def _snapshot_files(root: Path, *, include_modes: bool = False) -> dict[str, tuple]:
    snap: dict[str, tuple] = {}
    if not root.is_dir():
        return snap
    for cur, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        cur_p = Path(cur)
        for name in sorted(files):
            fp = cur_p / name
            rel = fp.relative_to(root).as_posix()
            if fp.is_symlink():
                snap[rel] = ("symlink", os.readlink(fp))
            else:
                snap[rel] = ("file", fp.read_bytes(), stat.S_IMODE(fp.stat().st_mode)) if include_modes else ("file", fp.read_bytes())
    return snap


def _snapshot_dirs(root: Path) -> set[str]:
    if not root.is_dir():
        return set()
    return {
        Path(cur).relative_to(root).as_posix()
        for cur, _, _ in os.walk(root, followlinks=False)
        if Path(cur) != root
    }


def _seed_unmanaged_portage(portage_dst: Path) -> dict[str, bytes]:
    unmanaged = {
        "custom.conf": b"# unmanaged portage root file\n",
        "repos.conf/manual.conf": b"[manual]\nlocation = /var/db/repos/manual\n",
        "package.accept_keywords/zz-autounmask": b"# autounmask keywords\napp-misc/foo ~amd64\n",
        "package.use/zz-autounmask": b"# autounmask use\napp-misc/foo bar\n",
        "package.use/99-local": b"# unmanaged local use\napp-misc/local foo\n",
        "env/cross-aarch64": b"# excluded cross file\n",
        "gnupg/trustdb.gpg": b"gpg-trust-sentinel\n",
    }
    for rel, data in unmanaged.items():
        fp = portage_dst / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(data)
    return unmanaged


class _FakeSystemd:
    """In-memory systemd simulator intercepting `subprocess.run` for realistic end-to-end tests."""

    def __init__(
        self,
        *,
        system_units: dict[str, tuple[str, bool]] | None = None,
        user_units: dict[str, tuple[str, bool]] | None = None,
        fail_disable: set[str] | None = None,
        on_cmd=None,
    ) -> None:
        self.units: dict[bool, dict[str, tuple[str, bool]]] = {
            False: {(u if "." in u else f"{u}.service"): st for u, st in (system_units or {}).items()},
            True: {(u if "." in u else f"{u}.service"): st for u, st in (user_units or {}).items()},
        }
        self.fail_disable: set[str] = set(fail_disable or ())
        self.on_cmd = on_cmd
        self.calls: list[list[str]] = []

    def _state(self, is_user: bool, unit: str) -> tuple[str, bool]:
        if unit in self.units[is_user]:
            return self.units[is_user][unit]
        norm = unit if "." in unit else f"{unit}.service"
        if norm in self.units[is_user]:
            return self.units[is_user][norm]
        return ("disabled", False)

    def _set_state(self, is_user: bool, unit: str, ufs: str, active: bool) -> None:
        if unit in self.units[is_user]:
            self.units[is_user][unit] = (ufs, active)
            return
        norm = unit if "." in unit else f"{unit}.service"
        self.units[is_user][norm if norm in self.units[is_user] else unit] = (ufs, active)

    def handle_subprocess_run(self, cmd: list[str], *args, **kwargs) -> subprocess.CompletedProcess:
        del args, kwargs
        raw = [str(c) for c in cmd]
        eff = raw[1:] if raw and raw[0] == "sudo" else raw
        if not eff or eff[0] != "systemctl":
            raise AssertionError(f"unexpected command in _FakeSystemd: {raw!r}")
        is_user = "--user" in eff
        rest = [t for t in eff[1:] if t != "--user"]
        action = rest[0]
        units = rest[rest.index("--") + 1 :] if "--" in rest else []
        if action == "show":
            blocks = []
            for u in units:
                ufs, act = self._state(is_user, u)
                ls = "not-found" if ufs == "not-found" else "loaded"
                blocks.append(f"LoadState={ls}\nUnitFileState={'' if ufs == 'not-found' else ufs}\nActiveState={'active' if act else 'inactive'}")
            return subprocess.CompletedProcess(raw, 0, "\n\n".join(blocks) + "\n", "")

        self.calls.append(eff)
        if self.on_cmd is not None:
            self.on_cmd(eff)

        has_now = "--now" in rest
        if action == "enable":
            for u in units:
                _, cur_act = self._state(is_user, u)
                self._set_state(is_user, u, "enabled", True if has_now else cur_act)
            return subprocess.CompletedProcess(raw, 0, "", "")
        if action == "disable":
            if any(u in self.fail_disable or (u if "." in u else f"{u}.service") in self.fail_disable for u in units):
                return subprocess.CompletedProcess(raw, 1, "", "simulated systemctl disable failure\n")
            for u in units:
                _, cur_act = self._state(is_user, u)
                self._set_state(is_user, u, "disabled", False if has_now else cur_act)
            return subprocess.CompletedProcess(raw, 0, "", "")
        raise AssertionError(f"unexpected systemctl action: {eff!r}")


class TestPortageDeletionConvergence(unittest.TestCase):
    def test_add_then_remove_overlays_binhost_keywords_env_prunes_files_dirs_and_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _, _ = _make_convergence_env(base)
            unmanaged = _seed_unmanaged_portage(ctx.portage_dst)
            mpath = portage.resolve_portage_manifest_path(ctx)

            # C1: overlays, binhost, keywords, env/, package.env/, package.use, package.mask
            c1_toml = (
                '[host]\narch = "amd64"\nmixins = ["binpkg", "base"]\n\n'
                '[hardware]\nmake_jobs = 4\n\n'
                '[portage]\nbinhost = "ustc"\nemerge_jobs = 2\npackages = ["app-editors/neovim", "gui-wm/niri::guru"]\n'
                'mask = ["app-misc/broken"]\n'
                '[portage.overlays]\n'
                'guru = "https://example.invalid/guru.git"\n'
                'custom = "https://example.invalid/custom.git"\n'
                '[portage.use]\n"media-video/mpv" = ["vaapi", "-dvd"]\n'
                '[portage.keywords]\n"*/*::locez" = "~amd64"\n'
            )
            (hdir / "host.toml").write_text(c1_toml, encoding="utf-8")
            (hdir / "env").mkdir()
            (hdir / "env" / "no-lto.conf").write_text('CFLAGS="-O2 -pipe"\n', encoding="utf-8")
            (hdir / "package.env").mkdir()
            (hdir / "package.env" / "00-nolto").write_text("app-misc/heavy no-lto.conf\n", encoding="utf-8")

            hrun = _make_hermetic_portage_run(ctx.portage_dst)
            with mock.patch.object(system, "run", side_effect=hrun):
                changed1, _ = _quiet(portage.apply_portage, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue(changed1)
            for rel in (
                "make.conf",
                "binrepos.conf/gentoo.conf",
                "repos.conf/guru.conf",
                "repos.conf/custom.conf",
                "package.accept_keywords/00-overlays",
                "env/no-lto.conf",
                "package.env/00-nolto",
            ):
                self.assertTrue((ctx.portage_dst / rel).is_file(), f"expected {rel} installed in C1")
            deployed_prof = ctx.repo_dst / "profiles" / "hosts" / "starlight"
            self.assertTrue((deployed_prof / "package.use").is_file())
            self.assertTrue((deployed_prof / "package.mask").is_file())

            man1 = portage.load_portage_manifest(mpath)
            self.assertIn("binrepos.conf/gentoo.conf", man1)
            self.assertIn("repos.conf/guru.conf", man1)
            self.assertIn("package.accept_keywords/00-overlays", man1)
            self.assertIn("env/no-lto.conf", man1)
            self.assertIn("package.env/00-nolto", man1)
            self.assertNotIn("package.accept_keywords/zz-autounmask", man1)
            self.assertNotIn("package.use/zz-autounmask", man1)

            # C2: remove overlays, binhost, keywords, env/, package.env/, use & mask
            c2_toml = (
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                '[hardware]\nmake_jobs = 4\n\n'
                '[portage]\nbinhost = "none"\nemerge_jobs = 2\npackages = ["app-editors/neovim"]\n'
            )
            (hdir / "host.toml").write_text(c2_toml, encoding="utf-8")
            shutil.rmtree(hdir / "env")
            shutil.rmtree(hdir / "package.env")

            # --dry-run mutates NEITHER disk NOR managed-portage.json
            pre_files = _snapshot_files(ctx.portage_dst)
            pre_manifest = mpath.read_bytes()
            with mock.patch.object(system, "run", side_effect=hrun):
                dry_changed, dry_out = _quiet(portage.apply_portage, ctx, system.resolve_host(ctx, "starlight"), dry_run=True)
            self.assertTrue(dry_changed)
            for pruned_rel in (
                "binrepos.conf/gentoo.conf",
                "repos.conf/guru.conf",
                "repos.conf/custom.conf",
                "package.accept_keywords/00-overlays",
                "env/no-lto.conf",
                "package.env/00-nolto",
            ):
                self.assertIn(f"[PRUNE] {ctx.portage_dst / pruned_rel}", dry_out)
            self.assertEqual(_snapshot_files(ctx.portage_dst), pre_files)
            self.assertEqual(mpath.read_bytes(), pre_manifest)

            # Apply C2: untouched managed files + empty parent dirs pruned; unmanaged & zz-autounmask untouched!
            with mock.patch.object(system, "run", side_effect=hrun):
                changed2, _ = _quiet(portage.apply_portage, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue(changed2)
            for rel in (
                "binrepos.conf/gentoo.conf",
                "repos.conf/guru.conf",
                "repos.conf/custom.conf",
                "package.accept_keywords/00-overlays",
                "env/no-lto.conf",
                "package.env/00-nolto",
            ):
                self.assertFalse((ctx.portage_dst / rel).exists(), f"{rel} should have been pruned")
            # Empty parent dirs are removed cleanly, non-empty dirs with unmanaged files remain!
            self.assertFalse((ctx.portage_dst / "binrepos.conf").exists())
            self.assertFalse((ctx.portage_dst / "package.env").exists())
            self.assertTrue((ctx.portage_dst / "env").is_dir())

            # Unmanaged files & zz-autounmask NEVER deleted
            for rel, data in unmanaged.items():
                self.assertEqual((ctx.portage_dst / rel).read_bytes(), data, f"unmanaged/protected {rel} was modified or deleted")

            # Compiled profile --delete removes dropped package.use & package.mask
            self.assertFalse((deployed_prof / "package.use").exists())
            self.assertFalse((deployed_prof / "package.mask").exists())
            self.assertTrue((deployed_prof / "parent").is_file())

            # Manifest cleaned & re-plan is strictly idempotent
            man2 = portage.load_portage_manifest(mpath)
            for rel in ("binrepos.conf/gentoo.conf", "repos.conf/guru.conf", "repos.conf/custom.conf", "package.accept_keywords/00-overlays", "env/no-lto.conf", "package.env/00-nolto"):
                self.assertNotIn(rel, man2)
            self.assertEqual(portage.plan_portage(ctx, system.resolve_host(ctx, "starlight")), [])

    def test_classic_make_conf_prune_keep_modified_and_zz_autounmask_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _, _ = _make_convergence_env(base, unified=False)
            unmanaged = _seed_unmanaged_portage(ctx.portage_dst)
            mpath = portage.resolve_portage_manifest_path(ctx)
            (hdir / "make.conf").write_text('COMMON_FLAGS="-O2 -pipe"\n', encoding="utf-8")
            (hdir / "repos.conf").mkdir()
            (hdir / "repos.conf" / "guru.conf").write_text("[guru]\nlocation = /var/db/repos/guru\n", encoding="utf-8")

            hrun = _make_hermetic_portage_run(ctx.portage_dst)
            with mock.patch.object(system, "run", side_effect=hrun):
                _quiet(portage.apply_portage, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue((ctx.portage_dst / "make.conf").is_file())
            self.assertTrue((ctx.portage_dst / "repos.conf" / "guru.conf").is_file())

            # Hand-edit guru.conf; leave make.conf untouched; even poison manifest with zz-autounmask entries!
            (ctx.portage_dst / "repos.conf" / "guru.conf").write_text("# hand-edited locally\n", encoding="utf-8")
            poisoned = portage.load_portage_manifest(mpath)
            poisoned["package.accept_keywords/zz-autounmask"] = portage._sha256_bytes(unmanaged["package.accept_keywords/zz-autounmask"])
            poisoned["package.use/zz-autounmask"] = portage._sha256_bytes(unmanaged["package.use/zz-autounmask"])
            portage.save_portage_manifest(mpath, poisoned, sudo=False)

            # Remove both make.conf and repos.conf/guru.conf from host declaration
            (hdir / "make.conf").unlink()
            (hdir / "repos.conf" / "guru.conf").unlink()

            plan = portage.plan_portage(ctx, system.resolve_host(ctx, "starlight"))
            self.assertIn(f"[PRUNE] {ctx.portage_dst / 'make.conf'}", plan)
            self.assertIn(f"[KEEP_MODIFIED] {ctx.portage_dst / 'repos.conf' / 'guru.conf'}", plan)
            self.assertFalse(any("zz-autounmask" in line for line in plan))

            with mock.patch.object(system, "run", side_effect=hrun):
                changed, out = _quiet(portage.apply_portage, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue(changed)
            self.assertIn("[KEEP_MODIFIED]", out)
            self.assertFalse((ctx.portage_dst / "make.conf").exists())
            self.assertEqual((ctx.portage_dst / "repos.conf" / "guru.conf").read_text(encoding="utf-8"), "# hand-edited locally\n")
            self.assertEqual((ctx.portage_dst / "package.accept_keywords" / "zz-autounmask").read_bytes(), unmanaged["package.accept_keywords/zz-autounmask"])
            self.assertEqual((ctx.portage_dst / "package.use" / "zz-autounmask").read_bytes(), unmanaged["package.use/zz-autounmask"])

    def test_portage_path_independence_bloom_c1_c2_equals_c2(self) -> None:
        c1_toml = (
            '[host]\narch = "amd64"\nmixins = ["binpkg", "base", "tools"]\n\n'
            '[hardware]\nmake_jobs = 8\n\n'
            '[portage]\nbinhost = "ustc"\nv3 = true\nemerge_jobs = 4\npackages = ["app-editors/neovim", "gui-wm/niri::guru"]\n'
            'mask = ["app-misc/broken"]\n'
            '[portage.overlays]\nguru = "https://example.invalid/guru.git"\n'
            '[portage.use]\n"media-video/mpv" = ["vaapi"]\n'
            '[portage.keywords]\n"*/*::locez" = "~amd64"\n'
        )
        c2_toml = (
            '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
            '[hardware]\nmake_jobs = 4\n\n'
            '[portage]\nbinhost = "none"\nemerge_jobs = 2\npackages = ["app-misc/jq"]\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx_a, hdir_a, _, _ = _make_convergence_env(base / "path_a")
            ctx_b, hdir_b, _, _ = _make_convergence_env(base / "path_b")
            _seed_unmanaged_portage(ctx_a.portage_dst)
            _seed_unmanaged_portage(ctx_b.portage_dst)

            # Path A: S -> C1 -> C2
            (hdir_a / "host.toml").write_text(c1_toml, encoding="utf-8")
            (hdir_a / "env").mkdir()
            (hdir_a / "env" / "no-lto.conf").write_text('CFLAGS="-O2"\n', encoding="utf-8")
            with mock.patch.object(system, "run", side_effect=_make_hermetic_portage_run(ctx_a.portage_dst)):
                _quiet(portage.apply_portage, ctx_a, system.resolve_host(ctx_a, "starlight"), dry_run=False)
                (hdir_a / "host.toml").write_text(c2_toml, encoding="utf-8")
                shutil.rmtree(hdir_a / "env")
                _quiet(portage.apply_portage, ctx_a, system.resolve_host(ctx_a, "starlight"), dry_run=False)

            # Path B: S -> C2 directly
            (hdir_b / "host.toml").write_text(c2_toml, encoding="utf-8")
            with mock.patch.object(system, "run", side_effect=_make_hermetic_portage_run(ctx_b.portage_dst)):
                _quiet(portage.apply_portage, ctx_b, system.resolve_host(ctx_b, "starlight"), dry_run=False)

            # Normalize path_a/path_b prefixes in make.profile & locezos.conf before comparing exact convergence
            files_a = _snapshot_files(ctx_a.portage_dst)
            files_b = _snapshot_files(ctx_b.portage_dst)
            for k in ("make.profile", "repos.conf/locezos.conf"):
                files_a.pop(k, None)
                files_b.pop(k, None)
            self.assertEqual(files_a, files_b)
            self.assertEqual(_snapshot_dirs(ctx_a.portage_dst), _snapshot_dirs(ctx_b.portage_dst))
            self.assertEqual(
                _snapshot_files(ctx_a.repo_dst / "profiles" / "hosts" / "starlight"),
                _snapshot_files(ctx_b.repo_dst / "profiles" / "hosts" / "starlight"),
            )
            man_a = portage.load_portage_manifest(portage.resolve_portage_manifest_path(ctx_a))
            man_b = portage.load_portage_manifest(portage.resolve_portage_manifest_path(ctx_b))
            man_a.pop("repos.conf/locezos.conf", None)
            man_b.pop("repos.conf/locezos.conf", None)
            self.assertEqual(man_a, man_b)

    def test_upgraded_already_in_bloom_host_bootstraps_portage_manifest_and_prunes_later(self) -> None:
        """Regression for CE-DEL3: no-op apply_portage bootstraps missing managed-portage.json."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _, _ = _make_convergence_env(base)
            mpath = portage.resolve_portage_manifest_path(ctx)
            c1_toml = (
                '[host]\narch = "amd64"\nmixins = ["binpkg", "base"]\n\n'
                '[hardware]\nmake_jobs = 4\n\n'
                '[portage]\nbinhost = "ustc"\nemerge_jobs = 2\n'
                '[portage.overlays]\nguru = "https://example.invalid/guru.git"\n'
            )
            (hdir / "host.toml").write_text(c1_toml, encoding="utf-8")
            hrun = _make_hermetic_portage_run(ctx.portage_dst)
            with mock.patch.object(system, "run", side_effect=hrun):
                _quiet(portage.apply_portage, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue((ctx.portage_dst / "repos.conf" / "guru.conf").is_file())
            self.assertTrue((ctx.portage_dst / "binrepos.conf" / "gentoo.conf").is_file())

            # Simulate an already-in-bloom host upgraded from before managed-portage.json existed
            mpath.unlink()
            self.assertEqual(portage.plan_portage(ctx, system.resolve_host(ctx, "starlight")), [])

            # --dry-run must NOT create managed-portage.json
            with mock.patch.object(system, "run", side_effect=hrun):
                dry_chg, _ = _quiet(portage.apply_portage, ctx, system.resolve_host(ctx, "starlight"), dry_run=True)
            self.assertFalse(dry_chg)
            self.assertFalse(mpath.exists())

            # Live no-op bloom bootstraps managed-portage.json even though changes == []
            with mock.patch.object(system, "run", side_effect=hrun):
                noop_chg, _ = _quiet(portage.apply_portage, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertFalse(noop_chg)
            self.assertTrue(mpath.is_file())
            bootstrapped = portage.load_portage_manifest(mpath)
            self.assertIn("repos.conf/guru.conf", bootstrapped)
            self.assertIn("binrepos.conf/gentoo.conf", bootstrapped)

            # Subsequent removal in C2 now prunes guru.conf & binrepos.conf cleanly!
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n[hardware]\nmake_jobs = 4\n\n[portage]\nbinhost = "none"\nemerge_jobs = 2\n',
                encoding="utf-8",
            )
            with mock.patch.object(system, "run", side_effect=hrun):
                chg2, _ = _quiet(portage.apply_portage, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue(chg2)
            self.assertFalse((ctx.portage_dst / "repos.conf" / "guru.conf").exists())
            self.assertFalse((ctx.portage_dst / "binrepos.conf").exists())


class TestEtcAndRealmDeletionConvergence(unittest.TestCase):
    def test_revoke_sudo_and_delete_user_prunes_sudoers_and_respects_keep_modified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, etc_root, _ = _make_convergence_env(base)
            (etc_root / "fstab").write_text("# unmanaged fstab\n", encoding="utf-8")
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                '[users.alice]\ngroups = ["wheel"]\nshell = "/usr/bin/fish"\nsudo = "wheel"\n\n'
                '[users.bob]\ngroups = ["wheel"]\nshell = "/bin/bash"\nsudo = "nopasswd"\n',
                encoding="utf-8",
            )
            with _with_umask(0o000):
                changed, _ = _quiet(layers._reconcile_etc, ctx, system.resolve_host(ctx, "starlight"), dry_run=False, etc_root=etc_root, run_hooks=False)
            self.assertTrue(changed)
            alice_sf = etc_root / "sudoers.d" / "90-locezos-alice"
            bob_sf = etc_root / "sudoers.d" / "90-locezos-bob"
            self.assertEqual(stat.S_IMODE(alice_sf.stat().st_mode), 0o440)
            self.assertEqual(stat.S_IMODE(bob_sf.stat().st_mode), 0o440)

            # C2: revoke alice sudo="wheel"->"none" AND delete [users.bob] entirely
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                '[users.alice]\ngroups = ["wheel"]\nshell = "/usr/bin/fish"\nsudo = "none"\n',
                encoding="utf-8",
            )
            # --dry-run touches neither disk nor manifest
            pre_manifest = ctx.etc_manifest_path.read_bytes()
            dry_changed, dry_out = _quiet(layers._reconcile_etc, ctx, system.resolve_host(ctx, "starlight"), dry_run=True, etc_root=etc_root, run_hooks=False)
            self.assertTrue(dry_changed)
            self.assertIn(f"[PRUNE] {alice_sf}", dry_out)
            self.assertIn(f"[PRUNE] {bob_sf}", dry_out)
            self.assertTrue(alice_sf.is_file() and bob_sf.is_file())
            self.assertEqual(ctx.etc_manifest_path.read_bytes(), pre_manifest)

            # Apply C2 -> both pruned cleanly
            applied, _ = _quiet(layers._reconcile_etc, ctx, system.resolve_host(ctx, "starlight"), dry_run=False, etc_root=etc_root, run_hooks=False)
            self.assertTrue(applied)
            self.assertFalse(alice_sf.exists())
            self.assertFalse(bob_sf.exists())
            man = layers.load_etc_manifest(ctx.etc_manifest_path)
            self.assertNotIn("sudoers.d/90-locezos-alice", man)
            self.assertNotIn("sudoers.d/90-locezos-bob", man)
            self.assertEqual((etc_root / "fstab").read_text(encoding="utf-8"), "# unmanaged fstab\n")

            # Re-add carol, hand-edit 90-locezos-carol, delete [users.carol] -> KEEP_MODIFIED preserves it!
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n[users.carol]\nsudo = "wheel"\n',
                encoding="utf-8",
            )
            _quiet(layers._reconcile_etc, ctx, system.resolve_host(ctx, "starlight"), dry_run=False, etc_root=etc_root, run_hooks=False)
            carol_sf = etc_root / "sudoers.d" / "90-locezos-carol"
            carol_sf.chmod(0o640)
            carol_sf.write_text("# manual edit\ncarol ALL=(ALL:ALL) ALL\n", encoding="utf-8")
            (hdir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n', encoding="utf-8")
            changed_keep, out_keep = _quiet(layers._reconcile_etc, ctx, system.resolve_host(ctx, "starlight"), dry_run=False, etc_root=etc_root, run_hooks=False)
            self.assertFalse(changed_keep)
            self.assertIn("[KEEP]", out_keep)
            self.assertTrue(carol_sf.is_file())

    def test_visudo_preflight_catches_invalid_sudoers_and_missing_binary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, etc_root, _ = _make_convergence_env(base)
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                '[etc."sudoers.d/99-broken"]\ncontent = "alice INVALID == BROKEN SYNTAX"\nmode = "0440"\n',
                encoding="utf-8",
            )
            spec = system.resolve_host(ctx, "starlight")

            # Real visudo -cf (if available) or mocked failure catches invalid syntax before install!
            if shutil.which("visudo") or Path("/usr/sbin/visudo").is_file() or Path("/sbin/visudo").is_file():
                with self.assertRaisesRegex(ValueError, "visudo validation failed"):
                    _quiet(layers._reconcile_etc, ctx, spec, dry_run=False, etc_root=etc_root, run_hooks=False)
            else:
                with mock.patch.object(layers.shutil, "which", return_value="/usr/sbin/visudo"), mock.patch.object(
                    system, "run", return_value=subprocess.CompletedProcess(["visudo"], 1, "", "syntax error")
                ), self.assertRaisesRegex(ValueError, "visudo validation failed"):
                    _quiet(layers._reconcile_etc, ctx, spec, dry_run=False, etc_root=etc_root, run_hooks=False)
            self.assertFalse((etc_root / "sudoers.d" / "99-broken").exists())
            self.assertFalse(ctx.etc_manifest_path.exists())

            # Missing visudo binary refuses to install valid sudoers!
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n[users.alice]\nsudo = "wheel"\n',
                encoding="utf-8",
            )
            with (
                mock.patch.object(layers.shutil, "which", return_value=None),
                mock.patch.object(Path, "is_file", autospec=True, side_effect=lambda p: False if str(p).endswith("/visudo") else os.path.isfile(p)),
                self.assertRaisesRegex(RuntimeError, "visudo not found"),
            ):
                _quiet(layers._reconcile_etc, ctx, system.resolve_host(ctx, "starlight"), dry_run=False, etc_root=etc_root, run_hooks=False)
            self.assertFalse((etc_root / "sudoers.d" / "90-locezos-alice").exists())

    def test_delete_keymap_etc_content_source_and_mixin_prunes_and_fires_reload_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, etc_root, _ = _make_convergence_env(base)
            (etc_root / "fstab").write_text("# unmanaged\n", encoding="utf-8")
            src_rules = hdir / "files" / "99-custom.rules"
            src_rules.parent.mkdir(parents=True)
            src_rules.write_text('ACTION=="add", SUBSYSTEM=="usb"\n', encoding="utf-8")
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base", "hardening"]\n\n'
                '[system]\nhostname = "starlight"\nkeymap = "us"\n\n'
                '[etc."sysctl.d/99-custom.conf"]\ncontent = "vm.swappiness = 10\\n"\nmode = "0644"\n\n'
                '[etc."udev/rules.d/99-custom.rules"]\nsource = "files/99-custom.rules"\n',
                encoding="utf-8",
            )
            _quiet(layers._reconcile_etc, ctx, system.resolve_host(ctx, "starlight"), dry_run=False, etc_root=etc_root, run_hooks=False)
            expected_created = (
                "hostname",
                "vconsole.conf",
                "sysctl.d/99-custom.conf",
                "udev/rules.d/99-custom.rules",
                "nftables.conf",
                "ssh/sshd_config.d/90-locezos-hardening.conf",
                "fail2ban/jail.d/10-sshd.local",
            )
            for rel in expected_created:
                self.assertTrue((etc_root / rel).is_file(), f"missing {rel} after C1 bloom")

            # C2: drop keymap, both [etc] entries (content & source), and hardening mixin
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n[system]\nhostname = "starlight"\n',
                encoding="utf-8",
            )
            fired_hooks: list[str] = []
            with mock.patch.object(layers, "run_etc_hooks", side_effect=lambda hs: fired_hooks.extend(h.name for h in hs)):
                changed, _ = _quiet(layers._reconcile_etc, ctx, system.resolve_host(ctx, "starlight"), dry_run=False, etc_root=etc_root, run_hooks=True)
            self.assertTrue(changed)
            self.assertTrue((etc_root / "hostname").is_file())
            self.assertEqual((etc_root / "fstab").read_text(encoding="utf-8"), "# unmanaged\n")
            for removed in (
                "vconsole.conf",
                "sysctl.d/99-custom.conf",
                "udev/rules.d/99-custom.rules",
                "nftables.conf",
                "ssh/sshd_config.d/90-locezos-hardening.conf",
                "fail2ban/jail.d/10-sshd.local",
            ):
                self.assertFalse((etc_root / removed).exists(), f"{removed} should have been pruned")
            # Reload hooks MUST fire on PRUNE (sysctl, udev, sshd, fail2ban), while skipping nftables on nftables.conf PRUNE
            for hname in ("sysctl", "udev", "sshd", "fail2ban"):
                self.assertIn(hname, fired_hooks)
            self.assertNotIn("nftables", fired_hooks)
            self.assertEqual(layers.plan_etc(ctx, system.resolve_host(ctx, "starlight"), etc_root=etc_root), [])

    def test_authorized_keys_strip_managed_block_preserving_manual_keys(self) -> None:
        existing = (
            f"{_ED25519_MANUAL_TOP}\n"
            f"{realm.AUTH_KEYS_BEGIN}\n"
            f"{_ED25519_MANAGED}\n"
            f"{realm.AUTH_KEYS_END}\n"
            f"{_ED25519_MANUAL_BOT}\n"
        )
        stripped = realm.merge_authorized_keys(existing, [])
        self.assertEqual(stripped, f"{_ED25519_MANUAL_TOP}\n{_ED25519_MANUAL_BOT}\n")
        self.assertNotIn(realm.AUTH_KEYS_BEGIN, stripped)
        self.assertNotIn(realm.AUTH_KEYS_END, stripped)
        self.assertNotIn(_ED25519_MANAGED, stripped)
        # Idempotent when called again on already-stripped file
        self.assertEqual(realm.merge_authorized_keys(stripped, []), stripped)
        # When file had ONLY managed keys, result is empty string
        only_managed = f"{realm.AUTH_KEYS_BEGIN}\n{_ED25519_MANAGED}\n{realm.AUTH_KEYS_END}\n"
        self.assertEqual(realm.merge_authorized_keys(only_managed, []), "")

        # End-to-end realm.plan_realm detects removed ssh_keys when AUTH_KEYS_BEGIN exists on disk
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, etc_root, _ = _make_convergence_env(base)
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n[users.alice]\nshell = "/bin/bash"\n',
                encoding="utf-8",
            )
            home_root = base / "home"
            ak = home_root / "alice" / ".ssh" / "authorized_keys"
            ak.parent.mkdir(parents=True)
            ak.parent.chmod(0o700)
            ak.write_text(existing, encoding="utf-8")
            ak.chmod(0o600)
            passwd = {"alice": {"shell": "/bin/bash", "home": str(home_root / "alice"), "groups": []}}
            actions = realm.plan_realm(ctx, system.resolve_host(ctx, "starlight"), etc_root=etc_root, passwd_entries=passwd, home_root=home_root)
            self.assertEqual(len(actions), 1)
            self.assertEqual(actions[0]["kind"], "ssh_keys")
            self.assertEqual(actions[0]["content"], stripped.encode("utf-8"))

    def test_etc_manifest_merge_order_updates_unchanged_declared_hash_for_later_prune(self) -> None:
        """Regression for CE-DEL4: fresh declared hashes overwrite stale manifest entries while keeping KEEP_MODIFIED."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, etc_root, _ = _make_convergence_env(base)
            # C1: declare a.conf ("v1") and b.conf ("x")
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                '[etc."a.conf"]\ncontent = "v1\\n"\n'
                '[etc."b.conf"]\ncontent = "x\\n"\n',
                encoding="utf-8",
            )
            _quiet(layers._reconcile_etc, ctx, system.resolve_host(ctx, "starlight"), dry_run=False, etc_root=etc_root, run_hooks=False)

            # Disk a.conf already equals C2's "v2", while C2 updates a.conf -> "v2" and drops b.conf
            (etc_root / "a.conf").write_text("v2\n", encoding="utf-8")
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                '[etc."a.conf"]\ncontent = "v2\\n"\n',
                encoding="utf-8",
            )
            chg2, _ = _quiet(layers._reconcile_etc, ctx, system.resolve_host(ctx, "starlight"), dry_run=False, etc_root=etc_root, run_hooks=False)
            self.assertTrue(chg2)
            self.assertFalse((etc_root / "b.conf").exists())
            # Manifest MUST record fresh sha256("v2\n"), NOT stale sha256("v1\n")
            self.assertEqual(layers.load_etc_manifest(ctx.etc_manifest_path)["a.conf"], layers._sha256_bytes(b"v2\n"))

            # C3: drop a.conf -> must PRUNE cleanly (never false KEEP_MODIFIED!)
            (hdir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n', encoding="utf-8")
            diffs3 = [(c.dst.name, c.action) for c in layers.plan_etc(ctx, system.resolve_host(ctx, "starlight"), etc_root=etc_root)]
            self.assertEqual(diffs3, [("a.conf", "PRUNE")])
            chg3, _ = _quiet(layers._reconcile_etc, ctx, system.resolve_host(ctx, "starlight"), dry_run=False, etc_root=etc_root, run_hooks=False)
            self.assertTrue(chg3)
            self.assertFalse((etc_root / "a.conf").exists())


class TestServicesDeletionConvergenceAndRemoteSafety(unittest.TestCase):
    def test_orphan_pruning_from_mixin_services_and_storage_trim_preserves_unmanaged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _, _ = _make_convergence_env(base)
            mpath = layers.resolve_services_manifest_path(ctx)
            systemd = _FakeSystemd(
                system_units={
                    "dbus.service": ("enabled", True),
                    "systemd-journald.service": ("enabled", True),
                    "tailscaled.service": ("disabled", False),
                    "cronie.service": ("disabled", False),
                    "fstrim.timer": ("disabled", False),
                },
                user_units={"pipewire.service": ("disabled", False)},
            )
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base", "tailscale"]\n\n'
                '[services]\nenable = ["cronie.service"]\nuser_enable = ["pipewire.service"]\n\n'
                '[storage]\ntrim = true\n',
                encoding="utf-8",
            )
            with mock.patch.object(subprocess, "run", side_effect=systemd.handle_subprocess_run):
                changed1, _ = _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue(changed1)
            self.assertEqual(
                layers.load_services_manifest(mpath),
                {"system": ["cronie.service", "fstrim.timer", "tailscaled.service"], "user": ["pipewire.service"]},
            )
            # Mark tailscaled & cronie & fstrim active as on a running host
            systemd.units[False]["tailscaled.service"] = ("enabled", True)
            systemd.units[False]["cronie.service"] = ("enabled", True)
            systemd.units[False]["fstrim.timer"] = ("enabled", True)
            systemd.calls.clear()

            # C2a: remove tailscale mixin, remove [services], set [storage] trim = false
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n[storage]\ntrim = false\n',
                encoding="utf-8",
            )
            # Dry-run mutates neither manifest nor systemd
            pre_man = mpath.read_bytes()
            with mock.patch.object(subprocess, "run", side_effect=systemd.handle_subprocess_run):
                dry_chg, dry_out = _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "starlight"), dry_run=True)
            self.assertTrue(dry_chg)
            self.assertEqual(systemd.calls, [])
            self.assertEqual(mpath.read_bytes(), pre_man)
            self.assertIn("kept active to avoid cutting remote session", dry_out)

            # Apply C2a
            with mock.patch.object(subprocess, "run", side_effect=systemd.handle_subprocess_run):
                chg2, out2 = _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue(chg2)
            self.assertIn(["systemctl", "disable", "--now", "--", "fstrim.timer"], systemd.calls)
            self.assertIn(["systemctl", "disable", "--now", "--", "cronie.service"], systemd.calls)
            self.assertIn(["systemctl", "--user", "disable", "--now", "--", "pipewire.service"], systemd.calls)
            self.assertIn(["systemctl", "disable", "--", "tailscaled.service"], systemd.calls)
            self.assertNotIn(["systemctl", "disable", "--now", "--", "tailscaled.service"], systemd.calls)
            self.assertIn("kept active to avoid cutting remote session", out2)
            # Unmanaged OS units completely untouched!
            self.assertEqual(systemd.units[False]["dbus.service"], ("enabled", True))
            self.assertEqual(systemd.units[False]["systemd-journald.service"], ("enabled", True))
            self.assertEqual(layers.load_services_manifest(mpath), {"system": [], "user": []})

            # C2b: also verify removing [storage] completely prunes fstrim.timer as an ORPHAN
            systemd.calls.clear()
            (hdir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n\n[storage]\ntrim = true\n', encoding="utf-8")
            with mock.patch.object(subprocess, "run", side_effect=systemd.handle_subprocess_run):
                _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            systemd.units[False]["fstrim.timer"] = ("enabled", True)
            systemd.calls.clear()
            (hdir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n', encoding="utf-8")
            with mock.patch.object(subprocess, "run", side_effect=systemd.handle_subprocess_run):
                chg3, _ = _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue(chg3)
            self.assertEqual(systemd.calls, [["systemctl", "disable", "--now", "--", "fstrim.timer"]])
            self.assertEqual(layers.load_services_manifest(mpath), {"system": [], "user": []})

    def test_vendor_preset_enabled_orphan_released_without_disabling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _, _ = _make_convergence_env(base)
            mpath = layers.resolve_services_manifest_path(ctx)
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n[services]\nenable = ["zfs.target"]\n',
                encoding="utf-8",
            )
            layers.save_services_manifest(
                mpath,
                {"system": ["zfs.target", "zfs-mount.service", "zfs-import-cache.service", "cronie.service"], "user": []},
                sudo=False,
            )
            calls: list[list[str]] = []

            def _fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess:
                c = cmd[1:] if cmd and cmd[0] == "sudo" else list(cmd)
                if c[:2] == ["systemctl", "show"]:
                    us = c[c.index("--") + 1 :]
                    blocks = []
                    for u in us:
                        preset = "enabled" if u.startswith("zfs") else "disabled"
                        blocks.append(f"LoadState=loaded\nUnitFileState=enabled\nActiveState=active\nUnitFilePreset={preset}")
                    return subprocess.CompletedProcess(cmd, 0, "\n\n".join(blocks) + "\n", "")
                calls.append(c)
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with mock.patch.object(subprocess, "run", side_effect=_fake_run):
                chg, _ = _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue(chg)
            # Only non-preset cronie.service is disabled; preset-enabled zfs-mount & zfs-import-cache are released untouched!
            self.assertEqual(calls, [["systemctl", "disable", "--now", "--", "cronie.service"]])
            self.assertEqual(layers.load_services_manifest(mpath), {"system": ["zfs.target"], "user": []})

            # Explicit [services].disable STILL disables even a vendor-preset-enabled unit
            calls.clear()
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n[services]\ndisable = ["zfs-share.service"]\n',
                encoding="utf-8",
            )
            with mock.patch.object(subprocess, "run", side_effect=_fake_run):
                chg2, _ = _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue(chg2)
            self.assertEqual(calls, [["systemctl", "disable", "--now", "--", "zfs-share.service"]])

    def test_all_remote_transport_units_with_and_without_suffix_never_pass_now(self) -> None:
        transport_base_names = (
            "sshd",
            "ssh",
            "tailscaled",
            "tsshd",
            "systemd-networkd",
            "NetworkManager",
        )
        self.assertEqual({f"{u}.service" for u in transport_base_names}, layers.REMOTE_TRANSPORT_UNITS)

        for suffix in ("", ".service"):
            units = [f"{u}{suffix}" for u in transport_base_names]
            canon_units = [f"{u}.service" for u in transport_base_names]
            # 1. Orphan disable path (seeded in managed-services.json with or without .service suffix)
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                ctx, hdir, _, _ = _make_convergence_env(base)
                mpath = layers.resolve_services_manifest_path(ctx)
                (hdir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n', encoding="utf-8")
                layers.save_services_manifest(mpath, {"system": units, "user": []}, sudo=False)
                self.assertEqual(layers.load_services_manifest(mpath), {"system": sorted(canon_units), "user": []})
                systemd = _FakeSystemd(system_units={u: ("enabled", True) for u in units})
                with mock.patch.object(subprocess, "run", side_effect=systemd.handle_subprocess_run):
                    chg, out = _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
                self.assertTrue(chg)
                for cu in canon_units:
                    self.assertIn(["systemctl", "disable", "--", cu], systemd.calls, f"missing safe orphan disable for {cu!r}")
                    self.assertIn(f"Disabled orphan {cu} (kept active to avoid cutting remote session", out)
                    self.assertEqual(systemd._state(False, cu), ("disabled", True), f"{cu!r} should remain active!")
                for call in systemd.calls:
                    self.assertNotIn("--now", call, f"--now MUST NEVER be passed for remote transport unit: {call!r}")

            # 2. Explicit disable path ([services].disable with or without .service suffix)
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                ctx, hdir, _, _ = _make_convergence_env(base)
                (hdir / "host.toml").write_text(
                    '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                    f'[services]\ndisable = {json.dumps(units)}\n',
                    encoding="utf-8",
                )
                systemd = _FakeSystemd(system_units={cu: ("enabled", True) for cu in canon_units})
                with mock.patch.object(subprocess, "run", side_effect=systemd.handle_subprocess_run):
                    chg, out = _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
                self.assertTrue(chg)
                self.assertEqual(len(systemd.calls), 1)
                self.assertEqual(systemd.calls[0][:3], ["systemctl", "disable", "--"])
                self.assertNotIn("--now", systemd.calls[0])
                for cu in canon_units:
                    self.assertIn(f"Disabled {cu} (kept active to avoid cutting remote session", out)
                    self.assertEqual(systemd.units[False][cu], ("disabled", True))

        # 3. Template, socket & case variants (CE-DEL1) MUST NEVER receive --now in either orphan or explicit paths
        variants = (
            "sshd@22.service",
            "tsshd@user.service",
            "sshd.socket",
            "ssh.socket",
            "SSHD.service",
            "networkmanager.service",
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _, _ = _make_convergence_env(base)
            mpath = layers.resolve_services_manifest_path(ctx)
            (hdir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n', encoding="utf-8")
            layers.save_services_manifest(mpath, {"system": list(variants), "user": []}, sudo=False)
            systemd = _FakeSystemd(system_units={v: ("enabled", True) for v in variants})
            with mock.patch.object(subprocess, "run", side_effect=systemd.handle_subprocess_run):
                chg, out = _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue(chg)
            for v in variants:
                self.assertIn(["systemctl", "disable", "--", v], systemd.calls, f"missing safe orphan disable for {v!r}")
                self.assertIn(f"Disabled orphan {v} (kept active to avoid cutting remote session", out)
                self.assertEqual(systemd._state(False, v), ("disabled", True))
            for call in systemd.calls:
                self.assertNotIn("--now", call, f"--now MUST NEVER be passed for variant {call!r}")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _, _ = _make_convergence_env(base)
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                f'[services]\ndisable = {json.dumps(list(variants))}\n',
                encoding="utf-8",
            )
            systemd = _FakeSystemd(system_units={v: ("enabled", True) for v in variants})
            with mock.patch.object(subprocess, "run", side_effect=systemd.handle_subprocess_run):
                chg, out = _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue(chg)
            self.assertEqual(len(systemd.calls), 1)
            self.assertEqual(systemd.calls[0][:3], ["systemctl", "disable", "--"])
            self.assertNotIn("--now", systemd.calls[0])
            for v in variants:
                self.assertIn(f"Disabled {v} (kept active to avoid cutting remote session", out)
                self.assertEqual(systemd.units[False][v], ("disabled", True))

    def test_pre_persist_manifest_before_orphan_disable_and_enable_before_orphan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _, _ = _make_convergence_env(base)
            mpath = layers.resolve_services_manifest_path(ctx)
            layers.save_services_manifest(mpath, {"system": ["old-orphan.service"], "user": []}, sudo=False)
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                '[services]\nenable = ["new-svc.service"]\ndisable = ["explicit-off.service"]\n',
                encoding="utf-8",
            )
            manifest_seen_during_orphan: list[dict[str, list[str]]] = []

            def _on_cmd(eff: list[str]) -> None:
                if eff == ["systemctl", "disable", "--now", "--", "old-orphan.service"]:
                    manifest_seen_during_orphan.append(layers.load_services_manifest(mpath))

            systemd = _FakeSystemd(
                system_units={
                    "old-orphan.service": ("enabled", True),
                    "new-svc.service": ("disabled", False),
                    "explicit-off.service": ("enabled", True),
                },
                on_cmd=_on_cmd,
            )
            with mock.patch.object(subprocess, "run", side_effect=systemd.handle_subprocess_run):
                chg, _ = _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue(chg)

            # 1. Exact ordering: enable -> explicit disable -> orphan disable
            self.assertEqual(
                systemd.calls,
                [
                    ["systemctl", "enable", "--", "new-svc.service"],
                    ["systemctl", "disable", "--now", "--", "explicit-off.service"],
                    ["systemctl", "disable", "--now", "--", "old-orphan.service"],
                ],
            )
            # 2. Pre-persist ordering: manifest on disk ALREADY updated BEFORE orphan disable --now executes!
            self.assertEqual(manifest_seen_during_orphan, [{"system": ["new-svc.service"], "user": []}])
            self.assertEqual(layers.load_services_manifest(mpath), {"system": ["new-svc.service"], "user": []})

    def test_failed_orphan_disable_re_added_for_retry_on_next_bloom(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _, _ = _make_convergence_env(base)
            mpath = layers.resolve_services_manifest_path(ctx)
            (hdir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n', encoding="utf-8")
            layers.save_services_manifest(mpath, {"system": ["flaky-orphan.service", "sshd.service"], "user": []}, sudo=False)

            manifest_mid_call: list[dict[str, list[str]]] = []
            systemd = _FakeSystemd(
                system_units={
                    "flaky-orphan.service": ("enabled", True),
                    "sshd.service": ("enabled", True),
                },
                fail_disable={"flaky-orphan.service", "sshd.service"},
                on_cmd=lambda _eff: manifest_mid_call.append(layers.load_services_manifest(mpath)),
            )
            # First bloom: disable returns rc=1 -> both re-added to manifest for retry!
            with mock.patch.object(subprocess, "run", side_effect=systemd.handle_subprocess_run):
                chg1, out1 = _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue(chg1)
            self.assertIn("kept in managed-services.json for retry", out1)
            # Manifest was cleared before running disables, then restored with failed units afterward
            self.assertEqual(manifest_mid_call, [{"system": [], "user": []}, {"system": [], "user": []}])
            self.assertEqual(layers.load_services_manifest(mpath), {"system": ["flaky-orphan.service", "sshd.service"], "user": []})

            # Second bloom: systemctl succeeds -> both retried and removed from manifest
            systemd.fail_disable.clear()
            systemd.calls.clear()
            with mock.patch.object(subprocess, "run", side_effect=systemd.handle_subprocess_run):
                chg2, _ = _quiet(layers._reconcile_services, ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertTrue(chg2)
            self.assertEqual(
                systemd.calls,
                [
                    ["systemctl", "disable", "--", "sshd.service"],
                    ["systemctl", "disable", "--now", "--", "flaky-orphan.service"],
                ],
            )
            self.assertEqual(layers.load_services_manifest(mpath), {"system": [], "user": []})


class TestVeilLastSecretOrphanPruning(unittest.TestCase):
    def test_deleting_last_age_secret_prunes_run_secrets_via_bloom_veil_without_age(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _, run_secrets = _make_convergence_env(base)
            (hdir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n', encoding="utf-8")
            (hdir / "veil.pub").write_text(f"{_FAKE_AGE_PUB}\n", encoding="utf-8")
            sdir = hdir / "secrets"
            sdir.mkdir()
            (sdir / "last_db.age").write_bytes(b"-----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n-----END AGE ENCRYPTED FILE-----\n")

            # Seed revealed live secret (0700 dir, 0400 file), then delete the very last .age file (0 .age left!)
            run_secrets.mkdir(mode=0o700)
            live_file = run_secrets / "last_db"
            live_file.write_bytes(b"super-secret\n")
            live_file.chmod(0o400)
            (sdir / "last_db.age").unlink()
            self.assertEqual(list(sdir.iterdir()), [])

            # Even with NO age binary and NO veil.key, bloom veil --dry-run previews and bloom veil prunes!
            with (
                mock.patch.object(veil, "DEFAULT_OUT_DIR", run_secrets),
                mock.patch.object(veil, "DEFAULT_KEY_PATH", base / "missing.key"),
                mock.patch("shutil.which", return_value=None),
            ):
                _, dry_out = _quiet(
                    packages.cmd_bloom,
                    ctx,
                    argparse.Namespace(host="starlight", target="veil", dry_run=True, diff=False, weave=False, yes=False),
                )
                self.assertIn(f"[PRUNE]  {live_file}", dry_out)
                self.assertTrue(live_file.is_file())

                _, apply_out = _quiet(
                    packages.cmd_bloom,
                    ctx,
                    argparse.Namespace(host="starlight", target="veil", dry_run=False, diff=False, weave=False, yes=False),
                )
                self.assertIn("Reconciled Veil secrets", apply_out)
                self.assertFalse(live_file.exists())

    def test_missing_secrets_dir_still_prunes_live_orphan_via_bloom_veil_without_age(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _, run_secrets = _make_convergence_env(base)
            (hdir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n', encoding="utf-8")
            self.assertFalse((hdir / "secrets").exists())
            self.assertFalse((hdir / "veil.pub").exists())

            run_secrets.mkdir(mode=0o700)
            live_file = run_secrets / "final_secret"
            live_file.write_bytes(b"secret-payload\n")
            live_file.chmod(0o400)
            outside = base / "outside.txt"
            outside.write_text("sacred\n", encoding="utf-8")
            live_link = run_secrets / "stale_link"
            live_link.symlink_to(outside)

            with (
                mock.patch.object(veil, "DEFAULT_OUT_DIR", run_secrets),
                mock.patch.object(veil, "DEFAULT_KEY_PATH", base / "missing.key"),
                mock.patch("shutil.which", return_value=None),
            ):
                _quiet(
                    packages.cmd_bloom,
                    ctx,
                    argparse.Namespace(host="starlight", target="veil", dry_run=False, diff=False, weave=False, yes=False),
                )
            self.assertFalse(live_file.exists())
            self.assertFalse(live_link.exists() or live_link.is_symlink())
            self.assertEqual(outside.read_text(encoding="utf-8"), "sacred\n")

            # Also verify `bloom` (target="all") prunes when secrets/ dir is absent and age is unavailable
            live_all = run_secrets / "orphan_via_all"
            live_all.write_bytes(b"secret2\n")
            live_all.chmod(0o400)
            with (
                mock.patch.object(veil, "DEFAULT_OUT_DIR", run_secrets),
                mock.patch.object(veil, "DEFAULT_KEY_PATH", base / "missing.key"),
                mock.patch("shutil.which", return_value=None),
                mock.patch.object(portage, "apply_portage", return_value=False),
                mock.patch.object(layers, "plan_etc", return_value=[]),
                mock.patch.object(layers, "inspect_services", return_value=[]),
                mock.patch.object(layers, "inspect_eselect", return_value=[]),
                mock.patch.object(portage, "load_profile_and_world", return_value=(None, set(), [])),
            ):
                _quiet(
                    packages.cmd_bloom,
                    ctx,
                    argparse.Namespace(host="starlight", target="all", dry_run=False, diff=False, weave=False, yes=False),
                )
            self.assertFalse(live_all.exists())


class TestCordisUnifiedEffectsLedgerConvergence(unittest.TestCase):
    def test_effects_json_tracks_and_prunes_across_portage_etc_extra_fhs_and_services(self) -> None:
        with _with_umask(0o000), tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, etc_root, _ = _make_convergence_env(base)
            fhs_roots = {"/boot/loader": base / "boot_loader", "/usr/local": base / "usr_local"}
            for r in fhs_roots.values():
                r.mkdir(parents=True, exist_ok=True)
            unmanaged = _seed_unmanaged_portage(ctx.portage_dst)
            (etc_root / "fstab").write_text("# unmanaged fstab\n", encoding="utf-8")
            (fhs_roots["/usr/local"] / "manual.txt").write_text("manual\n", encoding="utf-8")

            c1_toml = (
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                '[system]\nhostname = "starlight"\nkeymap = "us"\n\n'
                '[services]\nenable = ["cronie.service"]\n\n'
                '[etc."sysctl.d/99-a.conf"]\ncontent = "vm.swappiness = 10\\n"\n\n'
                '[etc."portage/env/no-lto.conf"]\ncontent = "CFLAGS=\\"-O2\\"\\n"\n\n'
                '[files."/etc/portage/postsync.d/90-hook"]\ncontent = "#!/bin/sh\\necho ok\\n"\nmode = "0755"\n\n'
                '[files."/boot/loader/loader.conf"]\ncontent = "timeout 3\\n"\n\n'
                '[files."/usr/local/bin/helper"]\ncontent = "#!/bin/sh\\necho help\\n"\nmode = "0755"\n'
            )
            (hdir / "host.toml").write_text(c1_toml, encoding="utf-8")
            systemd = _FakeSystemd(system_units={"dbus.service": ("enabled", True), "cronie.service": ("disabled", False)})
            hrun = _make_hermetic_portage_run(ctx.portage_dst)
            lpath = kernel.resolve_ledger_path(ctx)

            spec1 = system.resolve_host(ctx, "starlight")
            with mock.patch.object(system, "run", side_effect=hrun):
                _quiet(portage.apply_portage, ctx, spec1, dry_run=False)
            _quiet(layers._reconcile_etc, ctx, spec1, dry_run=False, etc_root=etc_root, fhs_roots=fhs_roots, run_hooks=False)
            with mock.patch.object(subprocess, "run", side_effect=systemd.handle_subprocess_run):
                _quiet(layers._reconcile_services, ctx, spec1, dry_run=False)

            ledger1 = kernel.load_ledger(lpath)
            for k in (
                "file:/etc/portage/env/no-lto.conf",
                "file:/etc/portage/postsync.d/90-hook",
                "file:/etc/sysctl.d/99-a.conf",
                "file:/etc/vconsole.conf",
                "file:/boot/loader/loader.conf",
                "file:/usr/local/bin/helper",
                "unit:system:cronie.service",
            ):
                self.assertIn(k, ledger1, f"expected {k} in unified effects.json after C1")
            self.assertEqual(stat.S_IMODE((ctx.portage_dst / "postsync.d/90-hook").stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE((fhs_roots["/usr/local"] / "bin/helper").stat().st_mode), 0o755)

            # C2: drop all declared extras, services & keymap
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n[system]\nhostname = "starlight"\n',
                encoding="utf-8",
            )
            systemd.units[False]["cronie.service"] = ("enabled", True)
            spec2 = system.resolve_host(ctx, "starlight")
            with mock.patch.object(system, "run", side_effect=hrun):
                _quiet(portage.apply_portage, ctx, spec2, dry_run=False)
            _quiet(layers._reconcile_etc, ctx, spec2, dry_run=False, etc_root=etc_root, fhs_roots=fhs_roots, run_hooks=False)
            with mock.patch.object(subprocess, "run", side_effect=systemd.handle_subprocess_run):
                _quiet(layers._reconcile_services, ctx, spec2, dry_run=False)

            # All removed files & empty subdirs pruned across every FHS root!
            for gone in (
                ctx.portage_dst / "env/no-lto.conf",
                ctx.portage_dst / "postsync.d/90-hook",
                ctx.portage_dst / "postsync.d",
                etc_root / "sysctl.d/99-a.conf",
                etc_root / "vconsole.conf",
                fhs_roots["/boot/loader"] / "loader.conf",
                fhs_roots["/usr/local"] / "bin/helper",
                fhs_roots["/usr/local"] / "bin",
            ):
                self.assertFalse(gone.exists(), f"{gone} should have been pruned in C2")

            # Unified effects.json dropped every removed key while retaining active hostname!
            ledger2 = kernel.load_ledger(lpath)
            for k in (
                "file:/etc/portage/env/no-lto.conf",
                "file:/etc/portage/postsync.d/90-hook",
                "file:/etc/sysctl.d/99-a.conf",
                "file:/etc/vconsole.conf",
                "file:/boot/loader/loader.conf",
                "file:/usr/local/bin/helper",
                "unit:system:cronie.service",
            ):
                self.assertNotIn(k, ledger2, f"stale key {k} remained in effects.json after C2")
            self.assertIn("file:/etc/hostname", ledger2)

            # Unmanaged files & zz-autounmask & unmanaged systemd units remain untouched!
            for rel, data in unmanaged.items():
                self.assertEqual((ctx.portage_dst / rel).read_bytes(), data)
            self.assertEqual((etc_root / "fstab").read_text(encoding="utf-8"), "# unmanaged fstab\n")
            self.assertEqual((fhs_roots["/usr/local"] / "manual.txt").read_text(encoding="utf-8"), "manual\n")
            self.assertEqual(systemd.units[False]["dbus.service"], ("enabled", True))


if __name__ == "__main__":
    unittest.main()
