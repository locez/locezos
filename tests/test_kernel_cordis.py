"""Comprehensive tests for the Cordis Spatiotemporal Microkernel & universal FHS projection."""

from __future__ import annotations

import argparse
import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from helpers import make_host_ctx, make_temp_repo
from locezos import ai, amber, config, draft, grimoire, kernel, layers, mix_ops, mixins, packages, portage, realm, system, veil
from locezos.context import Context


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


def _make_cordis_env(
    base: Path,
    host: str = "cordisbox",
    toml_text: str | None = None,
    *,
    split: bool = False,
) -> tuple[Context, Path, Path, dict[str, Path]]:
    fw = make_temp_repo(base / "locezos")
    (fw / "metadata").mkdir(parents=True, exist_ok=True)
    (fw / "metadata" / "layout.conf").write_text(
        "masters = gentoo\nprofile-formats = portage-2 profile-set\n",
        encoding="utf-8",
    )
    (fw / "profiles" / "mixins" / "tailscale" / "services").write_text("tailscaled.service\n", encoding="utf-8")
    (fw / "hosts" / "common" / "repos.conf").mkdir(parents=True, exist_ok=True)
    (fw / "hosts" / "common" / "repos.conf" / "locezos.conf").write_text(
        f"[locezos]\nlocation = {base / 'repos' / 'locezos'}\nauto-sync = no\n",
        encoding="utf-8",
    )
    if split:
        garden = make_temp_repo(base / "my-blooms", repo_name="my-blooms", with_mixins=False)
        (garden / "metadata").mkdir(parents=True, exist_ok=True)
        (garden / "metadata" / "layout.conf").write_text(
            "masters = gentoo locezos\nprofile-formats = portage-2 profile-set\n",
            encoding="utf-8",
        )
    else:
        garden = fw
    hdir = garden / "hosts" / host
    hdir.mkdir(parents=True, exist_ok=True)
    if toml_text is not None:
        (hdir / "host.toml").write_text(toml_text, encoding="utf-8")
    etc_root = base / "etc_live"
    etc_root.mkdir(parents=True, exist_ok=True)
    fhs_roots = {
        "/boot/loader": base / "boot_loader_live",
        "/usr/local": base / "usr_local_live",
    }
    for r in fhs_roots.values():
        r.mkdir(parents=True, exist_ok=True)
    ctx = Context(
        fw,
        garden,
        portage_dst=base / "etc" / "portage",
        repo_dst=base / "repos" / "locezos",
        etc_manifest_path=base / "state" / "managed-etc.json",
    )
    return ctx, hdir, etc_root, fhs_roots


def _make_hermetic_portage_run(portage_dst: Path):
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


# ---------------------------------------------------------------------------
# 1. Temporal Composability: Revertible Effects, Ledger, File Tree & Visudo
# ---------------------------------------------------------------------------

class TestCordisTemporalEffectsAndLedger(unittest.TestCase):
    def test_five_revertible_effect_types_keys_and_defaults(self) -> None:
        fe = kernel.FileEffect(Path("/etc/motd"), Path("/etc"), "motd", b"hi\n", 0o644, "host:files")
        be = kernel.BlockEffect(Path("/home/alice/.ssh/authorized_keys"), realm.AUTH_KEYS_BEGIN, ("ssh-ed25519 AAAA",), "provider:realm")
        ue = kernel.UnitEffect("sshd.service", "system", "enable", "provider:systemd")
        se = kernel.SecretEffect(Path("/run/secrets/db"), Path("/tmp/db.age"), "provider:veil")
        te = kernel.TreeSyncEffect("locezos", Path("/var/db/repos/locezos"), (Path("/src/profiles"),), "provider:portage")

        self.assertEqual((fe.kind, fe.key, fe.validator, fe.hook_tag, fe.protect), ("file", "file:/etc/motd", None, None, False))
        self.assertEqual((be.kind, be.key, be.mode), ("block", f"block:/home/alice/.ssh/authorized_keys#{realm.AUTH_KEYS_BEGIN}", 0o600))
        self.assertEqual((ue.kind, ue.key, ue.remote_safe), ("unit", "unit:system:sshd.service", False))
        self.assertEqual((se.kind, se.key, se.mode), ("secret", "secret:/run/secrets/db", 0o400))
        self.assertEqual((te.kind, te.key, te.excludes, te.delete), ("tree", "tree:/var/db/repos/locezos", (), True))

    def test_reconcile_effect_ledger_lifo_order_dry_run_atomic_and_corrupt_safety(self) -> None:
        with _with_umask(0o000), tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lpath = base / "state" / "effects.json"

            # Insert 4 keys in order k1 -> k2 -> k3 -> k4
            e1 = {
                "file:/etc/a.conf": {"root": "/etc", "rel": "a.conf", "sha256": "1"},
                "unit:system:sshd.service": {"scope": "system", "unit": "sshd.service"},
                "file:/usr/local/bin/t": {"root": "/usr/local", "rel": "bin/t", "sha256": "3"},
                "secret:/run/secrets/db": {"path": "/run/secrets/db"},
            }
            # dry_run computes changed/orphans without writing disk
            dry_chg, dry_orph = kernel.reconcile_effect_ledger(lpath, e1, dry_run=True, sudo=False)
            self.assertEqual(dry_chg, list(e1.keys()))
            self.assertEqual(dry_orph, [])
            self.assertFalse(lpath.exists())

            chg1, orph1 = kernel.reconcile_effect_ledger(lpath, e1, dry_run=False, sudo=False)
            self.assertEqual(chg1, list(e1.keys()))
            self.assertEqual(orph1, [])
            self.assertEqual(stat.S_IMODE(lpath.stat().st_mode), 0o644)
            self.assertEqual([p.name for p in lpath.parent.iterdir()], ["effects.json"])
            raw_doc = json.loads(lpath.read_text(encoding="utf-8"))
            self.assertEqual(raw_doc["version"], 1)
            self.assertEqual(raw_doc["order"], list(e1.keys()))

            # Drop k2 and k4, mutate k3, add k5 -> orphans MUST be LIFO [k4, k2]!
            e2 = {
                "file:/etc/a.conf": {"root": "/etc", "rel": "a.conf", "sha256": "1"},
                "file:/usr/local/bin/t": {"root": "/usr/local", "rel": "bin/t", "sha256": "3-updated"},
                "block:/home/alice/.ssh/authorized_keys#BEGIN": {"path": "/home/alice/.ssh/authorized_keys"},
            }
            chg2, orph2 = kernel.reconcile_effect_ledger(lpath, e2, dry_run=False, sudo=False)
            self.assertEqual(chg2, ["file:/usr/local/bin/t", "block:/home/alice/.ssh/authorized_keys#BEGIN"])
            self.assertEqual(orph2, ["secret:/run/secrets/db", "unit:system:sshd.service"])
            self.assertEqual(
                list(kernel.load_ledger(lpath).keys()),
                ["file:/etc/a.conf", "file:/usr/local/bin/t", "block:/home/alice/.ssh/authorized_keys#BEGIN"],
            )

            # Drop everything -> LIFO unwind order!
            chg3, orph3 = kernel.reconcile_effect_ledger(lpath, {}, dry_run=False, sudo=False)
            self.assertEqual(chg3, [])
            self.assertEqual(
                orph3,
                ["block:/home/alice/.ssh/authorized_keys#BEGIN", "file:/usr/local/bin/t", "file:/etc/a.conf"],
            )
            self.assertEqual(kernel.load_ledger(lpath), {})

            # Corrupt JSON, wrong version, non-dict, symlink & traversal/malformed entries never crash
            for bad_payload in (
                "{broken json",
                "[]",
                '"scalar"',
                json.dumps({"version": 99, "effects": {"file:/etc/a": {}}}),
                json.dumps({"version": 1, "effects": ["not-a-dict"]}),
            ):
                lpath.write_text(bad_payload, encoding="utf-8")
                self.assertEqual(kernel.load_ledger(lpath), {})

            # Mixed valid + adversarial keys: only canonical safe entries survive load_ledger
            lpath.write_text(
                json.dumps({
                    "version": 1,
                    "order": [
                        "file:/etc/ok.conf",
                        "file:/etc/../escape",
                        "file:/etc//dup",
                        "file:/etc/dir/",
                        "file:relative",
                        "block:/etc/no-marker",
                        "badkey",
                        "file:/etc/bad-rel",
                        "file:/etc/bad-path",
                        "file:/etc/non-dict",
                    ],
                    "effects": {
                        "file:/etc/ok.conf": {"root": "/etc", "rel": "ok.conf", "sha256": "abc"},
                        "file:/etc/../escape": {"sha256": "1"},
                        "file:/etc//dup": {"sha256": "1"},
                        "file:/etc/dir/": {"sha256": "1"},
                        "file:relative": {"sha256": "1"},
                        "block:/etc/no-marker": {"sha256": "1"},
                        "badkey": {"sha256": "1"},
                        "file:/etc/bad-rel": {"rel": "../escape"},
                        "file:/etc/bad-path": {"path": "/etc/../escape"},
                        "file:/etc/non-dict": "nope",
                    },
                }),
                encoding="utf-8",
            )
            self.assertEqual(list(kernel.load_ledger(lpath).keys()), ["file:/etc/ok.conf"])

            # Symlinked ledger file is refused safely by load_ledger
            victim = base / "victim.json"
            victim.write_text(json.dumps({"version": 1, "effects": {"file:/etc/ok.conf": {}}}), encoding="utf-8")
            lpath.unlink()
            lpath.symlink_to(victim)
            self.assertEqual(kernel.load_ledger(lpath), {})

            # resolve_ledger_path precedence
            ctx, _, _, _ = _make_cordis_env(base / "rpath")
            self.assertEqual(kernel.resolve_ledger_path(ctx, base / "explicit.json"), base / "explicit.json")
            with mock.patch.dict(os.environ, {"LOCEZOS_STATE_DIR": str(base / "envstate")}):
                self.assertEqual(kernel.resolve_ledger_path(ctx), base / "envstate" / "effects.json")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LOCEZOS_STATE_DIR", None)
                self.assertEqual(kernel.resolve_ledger_path(ctx), ctx.etc_manifest_path.parent / "effects.json")
                default_ctx = Context(ctx.framework_root, ctx.garden_root)
                self.assertEqual(kernel.resolve_ledger_path(default_ctx), kernel.DEFAULT_EFFECTS_LEDGER)

    def test_plan_file_tree_all_actions_zz_autounmask_canonical_and_symlink_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "root"
            root.mkdir()
            outside = base / "outside"
            outside.mkdir()
            outside_file = outside / "sacred.txt"
            outside_file.write_bytes(b"sacred\n")

            # Seed existing files
            (root / "same.conf").write_bytes(b"same\n")
            (root / "same.conf").chmod(0o644)
            (root / "mode_drift.conf").write_bytes(b"same\n")
            (root / "mode_drift.conf").chmod(0o600)
            (root / "content_drift.conf").write_bytes(b"old\n")
            (root / "content_drift.conf").chmod(0o644)
            (root / "sym_replace.conf").symlink_to(outside_file)
            (root / "conflict_dir").mkdir()
            (root / "prune_me.conf").write_bytes(b"tracked-v1\n")
            (root / "keep_me.conf").write_bytes(b"hand-edited\n")
            (root / "zz-autounmask").write_bytes(b"app-misc/foo ~amd64\n")
            (root / "zz-autounmask").chmod(0o644)
            (root / "prune_link").symlink_to("target-a")
            (root / "keep_link").symlink_to("target-edited")
            (root / "escape_dir").symlink_to(outside)

            desired = {
                "new.conf": (b"new\n", 0o644, None, None),
                "same.conf": (b"same\n", 0o644, None, None),
                "mode_drift.conf": (b"same\n", 0o644, None, None),
                "content_drift.conf": (b"updated\n", 0o644, None, None),
                "sym_replace.conf": (b"regular\n", 0o644, None, None),
                "conflict_dir": (b"cannot-overwrite-dir\n", 0o644, None, None),
                "zz-autounmask": (b"app-misc/foo ~amd64\n", 0o644, None, None),
                # Adversarial paths that MUST be ignored silently
                "../escape.conf": (b"pwn\n", 0o644, None, None),
                "/abs.conf": (b"pwn\n", 0o644, None, None),
                "a//b.conf": (b"pwn\n", 0o644, None, None),
                "escape_dir/sacred.txt": (b"pwn\n", 0o644, None, None),
            }
            tracked = {
                "prune_me.conf": kernel.sha256_bytes(b"tracked-v1\n"),
                "keep_me.conf": kernel.sha256_bytes(b"original-v1\n"),
                "prune_link": "symlink:target-a",
                "keep_link": "symlink:target-orig",
                "zz-autounmask": kernel.sha256_bytes(b"app-misc/foo ~amd64\n"),
                "../outside/sacred.txt": kernel.sha256_bytes(b"sacred\n"),
                "escape_dir/sacred.txt": kernel.sha256_bytes(b"sacred\n"),
            }
            ops, next_tracked = kernel.plan_file_tree(
                root,
                desired,
                tracked,
                protect_names=frozenset({"zz-autounmask"}),
            )
            by_rel = {op.rel: op for op in ops}
            self.assertEqual(by_rel["new.conf"].action, "NEW")
            self.assertNotIn("same.conf", by_rel)
            self.assertEqual(by_rel["mode_drift.conf"].action, "UPDATE")
            self.assertEqual(by_rel["content_drift.conf"].action, "UPDATE")
            self.assertEqual(by_rel["sym_replace.conf"].action, "UPDATE")
            self.assertEqual(by_rel["conflict_dir"].action, "CONFLICT_DIR")
            self.assertEqual(by_rel["prune_me.conf"].action, "PRUNE")
            self.assertEqual(by_rel["keep_me.conf"].action, "KEEP_MODIFIED")
            self.assertEqual(by_rel["prune_link"].action, "PRUNE")
            self.assertEqual(by_rel["keep_link"].action, "KEEP_MODIFIED")
            self.assertEqual(next_tracked["keep_link"], "symlink:target-orig")

            # Protected name & adversarial paths never appear in ops or tracked output
            self.assertNotIn("zz-autounmask", by_rel)
            self.assertNotIn("zz-autounmask", next_tracked)
            for bad in ("../escape.conf", "/abs.conf", "a//b.conf", "escape_dir/sacred.txt", "../outside/sacred.txt"):
                self.assertNotIn(bad, by_rel)
                self.assertNotIn(bad, next_tracked)
            self.assertNotIn("conflict_dir", next_tracked)
            self.assertEqual(next_tracked["keep_me.conf"], kernel.sha256_bytes(b"original-v1\n"))
            self.assertEqual(next_tracked["new.conf"], kernel.sha256_bytes(b"new\n"))

            # Even when zz-autounmask is NOT in desired, protect_names prevents PRUNE!
            ops_drop, _ = kernel.plan_file_tree(
                root,
                {},
                {"zz-autounmask": kernel.sha256_bytes(b"app-misc/foo ~amd64\n")},
                protect_names=frozenset({"zz-autounmask"}),
            )
            self.assertEqual(ops_drop, [])
            self.assertEqual(outside_file.read_bytes(), b"sacred\n")

    def test_prune_empty_dirs_and_visudo_install_file_bytes(self) -> None:
        with _with_umask(0o000), tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            stop = base / "root"
            nested = stop / "a" / "b" / "c"
            nested.mkdir(parents=True)
            sibling = stop / "a" / "keep"
            sibling.mkdir()
            (sibling / "stay.txt").write_text("stay\n", encoding="utf-8")

            # Prune from deleted file path inside a/b/c -> removes c and b, stops at non-empty a & never removes stop
            deleted = nested / "gone.conf"
            kernel.prune_empty_dirs(deleted, stop, sudo=False)
            self.assertFalse((stop / "a" / "b").exists())
            self.assertTrue((stop / "a").is_dir())
            self.assertTrue((sibling / "stay.txt").is_file())

            # Remove sibling file and prune -> removes keep and a, stops strictly below stop
            (sibling / "stay.txt").unlink()
            kernel.prune_empty_dirs(sibling / "stay.txt", stop, sudo=False)
            self.assertFalse((stop / "a").exists())
            self.assertTrue(stop.is_dir())

            # Never deletes symlinked directory
            ext_empty = base / "ext_empty"
            ext_empty.mkdir()
            sym_dir = stop / "sym_dir"
            sym_dir.symlink_to(ext_empty)
            kernel.prune_empty_dirs(sym_dir, stop, sudo=False)
            self.assertTrue(sym_dir.is_symlink())
            self.assertTrue(ext_empty.is_dir())

            # install_file_bytes exact mode under umask 0000 + visudo validation
            script_dst = stop / "bin" / "tool.sh"
            kernel.install_file_bytes(script_dst, b"#!/bin/sh\necho ok\n", 0o755, sudo=False)
            self.assertEqual(stat.S_IMODE(script_dst.stat().st_mode), 0o755)
            self.assertEqual([p.name for p in script_dst.parent.iterdir()], ["tool.sh"])

            # Unknown validator rejected cleanly without writing destination
            bad_val_dst = stop / "bad_val.conf"
            with self.assertRaisesRegex(ValueError, "unknown file validator"):
                kernel.install_file_bytes(bad_val_dst, b"x\n", 0o644, sudo=False, validator="unknown-v")
            self.assertFalse(bad_val_dst.exists())

            # visudo -cf validation: valid passes, invalid fails, missing visudo refuses
            sudoers_ok = stop / "sudoers.d" / "90-locezos-alice"
            sudoers_bad = stop / "sudoers.d" / "90-locezos-broken"
            if shutil.which("visudo") or Path("/usr/sbin/visudo").is_file() or Path("/sbin/visudo").is_file():
                kernel.install_file_bytes(sudoers_ok, b"alice ALL=(ALL:ALL) ALL\n", 0o440, sudo=False, validator="visudo")
                self.assertEqual(stat.S_IMODE(sudoers_ok.stat().st_mode), 0o440)
                with self.assertRaisesRegex(ValueError, "visudo validation failed"):
                    kernel.install_file_bytes(sudoers_bad, b"alice INVALID == SYNTAX\n", 0o440, sudo=False, validator="visudo")
            else:
                with mock.patch.object(kernel.shutil, "which", return_value="/usr/sbin/visudo"), mock.patch.object(
                    system, "run", return_value=subprocess.CompletedProcess(["visudo"], 0, "", "")
                ):
                    kernel.install_file_bytes(sudoers_ok, b"alice ALL=(ALL:ALL) ALL\n", 0o440, sudo=False, validator="visudo")
                self.assertEqual(stat.S_IMODE(sudoers_ok.stat().st_mode), 0o440)
                with mock.patch.object(kernel.shutil, "which", return_value="/usr/sbin/visudo"), mock.patch.object(
                    system, "run", return_value=subprocess.CompletedProcess(["visudo"], 1, "", "parse error")
                ), self.assertRaisesRegex(ValueError, "visudo validation failed"):
                    kernel.install_file_bytes(sudoers_bad, b"alice INVALID == SYNTAX\n", 0o440, sudo=False, validator="visudo")
            self.assertFalse(sudoers_bad.exists())

            with (
                mock.patch.object(kernel.shutil, "which", return_value=None),
                mock.patch.object(Path, "is_file", autospec=True, side_effect=lambda p: False if str(p).endswith("/visudo") else os.path.isfile(p)),
                self.assertRaisesRegex(RuntimeError, "visudo not found"),
            ):
                kernel.install_file_bytes(stop / "sudoers.d" / "90-no-bin", b"alice ALL=(ALL:ALL) ALL\n", 0o440, sudo=False, validator="visudo")
            self.assertFalse((stop / "sudoers.d" / "90-no-bin").exists())


# ---------------------------------------------------------------------------
# 2. Spatial Composability: Reactive Coeffects, Cycles, Collisions & Host Fibers
# ---------------------------------------------------------------------------

class TestCordisSpatialFibersAndCoeffects(unittest.TestCase):
    def test_fiber_topological_activation_order_independent_and_coeffects(self) -> None:
        def _build_specs(log: list[str]) -> list[kernel.FiberSpec]:
            def _setup_a(scope: kernel.FiberScope) -> None:
                log.append("a")
                scope.provide("svc_a", {"ports": []})
                scope.emit(kernel.UnitEffect("a.service", "system", "enable", "a"))

            def _setup_b(scope: kernel.FiberScope) -> None:
                log.append("b")
                a = scope.service("svc_a")
                self.assertIsNotNone(a)
                self.assertIsNone(scope.service("absent_opt"))
                scope.provide("svc_b", "ready")
                scope.emit(kernel.FileEffect(Path("/etc/b.conf"), Path("/etc"), "b.conf", b"b\n", 0o644, "b"))

            def _setup_c(scope: kernel.FiberScope) -> None:
                log.append("c")
                self.assertEqual(scope.service("svc_b"), "ready")
                scope.emit(kernel.FileEffect(Path("/etc/c.conf"), Path("/etc"), "c.conf", b"c\n", 0o644, "c"))

            def _setup_deactivated(scope: kernel.FiberScope) -> None:
                log.append("should-never-run")

            return [
                kernel.FiberSpec("a", provides=("svc_a",), setup=_setup_a),
                kernel.FiberSpec("b", provides=("svc_b",), inject=("svc_a",), optional=("absent_opt",), setup=_setup_b),
                kernel.FiberSpec("c", inject=("svc_a", "svc_b"), setup=_setup_c),
                kernel.FiberSpec("d_missing", provides=("svc_d",), inject=("nonexistent",), setup=_setup_deactivated),
                kernel.FiberSpec("e_transitive", inject=("svc_d",), setup=_setup_deactivated),
            ]

        baseline_active = baseline_inactive = baseline_effects = None
        # Test a wide slice of permutations of the 5 fibers
        for perm in itertools.islice(itertools.permutations(range(5)), 0, 120, 5):
            log: list[str] = []
            specs = _build_specs(log)
            fctx = kernel.FiberContext()
            for idx in perm:
                fctx.register(specs[idx])
            active = fctx.resolve()
            self.assertEqual(active, ("a", "b", "c"))
            self.assertEqual(log, ["a", "b", "c"])
            self.assertEqual(fctx.inactive_fibers(), {"d_missing": ("nonexistent",), "e_transitive": ("svc_d",)})
            if baseline_active is None:
                baseline_active, baseline_inactive, baseline_effects = active, fctx.inactive_fibers(), fctx.effects()
            else:
                self.assertEqual(active, baseline_active)
                self.assertEqual(fctx.inactive_fibers(), baseline_inactive)
                self.assertEqual(fctx.effects(), baseline_effects)

        # Accessing undeclared service raises KeyError
        fctx_err = kernel.FiberContext()
        fctx_err.provide("ext", 123)
        fctx_err.register(kernel.FiberSpec("bad_reader", setup=lambda s: s.service("ext")))
        with self.assertRaises(KeyError):
            fctx_err.resolve()

    def test_fiber_cycles_duplicate_providers_and_effect_collisions(self) -> None:
        # 1. Self-cycle
        fc_self = kernel.FiberContext()
        fc_self.register(kernel.FiberSpec("self", provides=("x",), inject=("x",)))
        with self.assertRaisesRegex(ValueError, "cyclic fiber dependency"):
            fc_self.resolve()

        # 2. 2-node cycle
        fc_2 = kernel.FiberContext()
        fc_2.register(kernel.FiberSpec("f1", provides=("x",), inject=("y",)))
        fc_2.register(kernel.FiberSpec("f2", provides=("y",), inject=("x",)))
        with self.assertRaisesRegex(ValueError, "cyclic fiber dependency"):
            fc_2.resolve()

        # 3. 3-node cycle involving optional coeffect
        fc_3 = kernel.FiberContext()
        fc_3.register(kernel.FiberSpec("f1", provides=("a",), optional=("c",)))
        fc_3.register(kernel.FiberSpec("f2", provides=("b",), inject=("a",)))
        fc_3.register(kernel.FiberSpec("f3", provides=("c",), inject=("b",)))
        with self.assertRaisesRegex(ValueError, "cyclic fiber dependency"):
            fc_3.resolve()

        # 4. Duplicate fiber name / empty fiber name / duplicate service provider
        fc_dup = kernel.FiberContext()
        with self.assertRaises(ValueError):
            fc_dup.register(kernel.FiberSpec(""))
        fc_dup.register(kernel.FiberSpec("one", provides=("s",)))
        with self.assertRaises(ValueError):
            fc_dup.register(kernel.FiberSpec("one"))
        fc_dup.register(kernel.FiberSpec("two", provides=("s",)))
        with self.assertRaisesRegex(ValueError, "duplicate service provider"):
            fc_dup.resolve()

        # 5. Distinct fibers emitting duplicate effect.key -> EffectCollisionError
        fc_col = kernel.FiberContext()
        fc_col.register(kernel.FiberSpec("alpha", setup=lambda s: s.emit(kernel.FileEffect(Path("/etc/dup.conf"), Path("/etc"), "dup.conf", b"a\n", 0o644, "alpha"))))
        fc_col.register(kernel.FiberSpec("beta", setup=lambda s: s.emit(kernel.FileEffect(Path("/etc/dup.conf"), Path("/etc"), "dup.conf", b"b\n", 0o644, "beta"))))
        with self.assertRaises(kernel.EffectCollisionError) as cm:
            fc_col.resolve()
        self.assertEqual(cm.exception.key, "file:/etc/dup.conf")
        self.assertEqual((cm.exception.first_fiber, cm.exception.second_fiber), ("alpha", "beta"))

        # 6. Same fiber emitting identical effect is idempotent; conflicting payload raises EffectCollisionError
        fc_same = kernel.FiberContext()
        eff1 = kernel.UnitEffect("sshd.service", "system", "enable", "solo")
        fc_same.register(kernel.FiberSpec("solo", setup=lambda s: (s.emit(eff1), s.emit(eff1))))
        fc_same.resolve()
        self.assertEqual(fc_same.effects("unit"), [eff1])

        fc_same_bad = kernel.FiberContext()
        eff2 = kernel.UnitEffect("sshd.service", "system", "disable", "solo")
        fc_same_bad.register(kernel.FiberSpec("solo", setup=lambda s: (s.emit(eff1), s.emit(eff2))))
        with self.assertRaises(kernel.EffectCollisionError):
            fc_same_bad.resolve()

    def test_build_host_fibers_tailscale_firewall_coeffect_present_vs_absent_and_seams(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # Case A: hardening + tailscale + realm + veil + [files] -> firewall PRESENT
            ctx_a, hdir_a, etc_a, fhs_a = _make_cordis_env(
                base / "with_fw",
                toml_text=(
                    '[host]\narch = "amd64"\nmixins = ["base", "hardening", "tailscale"]\n\n'
                    '[system]\nhostname = "cordisbox"\n\n'
                    '[users.alice]\nsudo = "wheel"\nssh_keys = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey1234567890 alice@box"]\n\n'
                    '[network]\nssh_port = 2222\nopen_tcp_ports = [443]\n\n'
                    '[storage]\ntrim = true\n\n'
                    '[files."/usr/local/bin/hello"]\ncontent = "#!/bin/sh\\necho hi\\n"\nmode = "0755"\n'
                ),
            )
            (hdir_a / "veil.pub").write_text("age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p\n", encoding="utf-8")
            (hdir_a / "secrets").mkdir()
            (hdir_a / "secrets" / "api.age").write_bytes(b"-----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n-----END AGE ENCRYPTED FILE-----\n")

            fctx_a = layers.build_host_fibers(ctx_a, system.resolve_host(ctx_a, "cordisbox"), etc_root=etc_a, fhs_roots=fhs_a)
            self.assertIsInstance(fctx_a.service("fhs"), kernel.FhsSeam)
            self.assertIsInstance(fctx_a.service("package"), kernel.PackageSeam)
            self.assertIsInstance(fctx_a.service("init"), kernel.InitSeam)
            self.assertIsInstance(fctx_a.service("firewall"), kernel.FirewallSeam)
            self.assertEqual(fctx_a.inactive_fibers(), {})
            active_a = fctx_a.active_fibers()
            self.assertIn("provider:firewall", active_a)
            self.assertIn("mixin:tailscale", active_a)
            self.assertLess(active_a.index("provider:firewall"), active_a.index("mixin:tailscale"))
            fw = fctx_a.service("firewall")
            self.assertIn(("udp", "41641", "mixin:tailscale"), fw.rules)
            self.assertIn(("tcp", "2222", "host:network"), fw.rules)
            self.assertIn(("tcp", "443", "host:network"), fw.rules)

            # Verify emitted effects across all 5 kinds
            by_key = {e.key: e for e in fctx_a.effects()}
            self.assertIn("unit:system:tailscaled.service", by_key)
            self.assertEqual(by_key["unit:system:tailscaled.service"].fiber_id, "mixin:tailscale")
            self.assertIn("unit:system:fstrim.timer", by_key)
            self.assertIn(f"file:{(etc_a / 'sudoers.d' / '90-locezos-alice').as_posix()}", by_key)
            self.assertEqual(by_key[f"file:{(etc_a / 'sudoers.d' / '90-locezos-alice').as_posix()}"].validator, "visudo")
            self.assertIn(f"file:{(fhs_a['/usr/local'] / 'bin' / 'hello').as_posix()}", by_key)
            self.assertIn(f"block:/home/alice/.ssh/authorized_keys#{realm.AUTH_KEYS_BEGIN}", by_key)
            self.assertIn(f"secret:{(veil.DEFAULT_OUT_DIR / 'api').as_posix()}", by_key)

            # Case B: tailscale WITHOUT hardening/network -> firewall ABSENT, graceful degradation!
            ctx_b, _, etc_b, fhs_b = _make_cordis_env(
                base / "no_fw",
                toml_text='[host]\narch = "amd64"\nmixins = ["base", "tailscale"]\n',
            )
            fctx_b = layers.build_host_fibers(ctx_b, system.resolve_host(ctx_b, "cordisbox"), etc_root=etc_b, fhs_roots=fhs_b)
            self.assertNotIn("provider:firewall", fctx_b.active_fibers())
            self.assertIsNone(fctx_b.service("firewall"))
            self.assertIn("mixin:tailscale", fctx_b.active_fibers())
            self.assertEqual(fctx_b.inactive_fibers(), {})
            self.assertTrue(any(e.key == "unit:system:tailscaled.service" for e in fctx_b.effects("unit")))

            # Case C: Two independent sibling mixins shipping the same /etc file -> EffectCollisionError
            ctx_c, _, etc_c, fhs_c = _make_cordis_env(
                base / "collide",
                toml_text='[host]\narch = "amd64"\nmixins = ["base", "tools", "dev"]\n',
            )
            for mn in ("tools", "dev"):
                p = ctx_c.framework_root / "profiles" / "mixins" / mn / "etc" / "clash.conf"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(f"owner={mn}\n", encoding="utf-8")
            spec_c = system.resolve_host(ctx_c, "cordisbox")
            with self.assertRaises(kernel.EffectCollisionError) as cm_col:
                layers.build_host_fibers(ctx_c, spec_c, etc_root=etc_c, fhs_roots=fhs_c)
            self.assertIn("clash.conf", cm_col.exception.key)
            # ai.collect_context_snapshot surfaces fiber_collision without crashing
            with mock.patch.object(layers, "inspect_host_state", return_value={"portage": [], "etc": [], "etc_hooks": [], "services": [], "eselect": [], "kernel": layers.KernelStatus("NONE", None, None, None)}):
                snap = ai.collect_context_snapshot(ctx_c, spec_c, include_doctor=False, probe_local=False)
            self.assertIn("clash.conf", str(snap.get("fiber_collision", "")))


# ---------------------------------------------------------------------------
# 3. Three-Role Seams, Universal FHS Projection, Crossdev, Draft, Export & Distill
# ---------------------------------------------------------------------------

class TestCordisUniversalFhsProjectionAndSeams(unittest.TestCase):
    def test_portage_provider_satisfies_package_seam_and_universal_etc_portage_convergence(self) -> None:
        prov = portage.PortageProvider()
        self.assertIsInstance(prov, kernel.PackageSeam)
        self.assertEqual(prov.name, "portage")

        with _with_umask(0o000), tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            c1_toml = (
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                '[network]\nssh_port = 2222\n\n'
                '[etc."portage/env/no-mold-lto.conf"]\ncontent = "CFLAGS=\\"-O2 -pipe\\"\\n"\n\n'
                '[etc."portage/package.env/sunshine"]\ncontent = "net-misc/sunshine no-mold-lto.conf\\n"\n\n'
                '[etc."portage/sets.conf"]\ncontent = "[locezos]\\nclass = portage.sets.files.StaticFileSet\\n"\n\n'
                '[etc."portage/patches/sys-kernel/x.patch"]\ncontent = "--- a/x\\n+++ b/x\\n"\n\n'
                '[files."/etc/portage/postsync.d/90-hook.tmpl"]\ncontent = "#!/bin/sh\\necho $host:$ssh_port\\n"\nmode = "0755"\n\n'
                '[files."/etc/portage/postsync.d/91-src-hook"]\nsource = "files/hook.sh.tmpl"\n'
            )
            ctx, hdir, _, _ = _make_cordis_env(base, toml_text=c1_toml)
            src_hook = hdir / "files" / "hook.sh.tmpl"
            src_hook.parent.mkdir(parents=True)
            src_hook.write_text("#!/bin/sh\necho src-$host:$ssh_port\n", encoding="utf-8")
            src_hook.chmod(0o755)
            spec = system.resolve_host(ctx, "cordisbox")

            # PortageProvider.compile_effects emits FileEffects for all 5 arbitrary /etc/portage files
            effs = prov.compile_effects(ctx, spec)
            eff_by_key = {e.key: e for e in effs}
            for rel in (
                "env/no-mold-lto.conf",
                "package.env/sunshine",
                "sets.conf",
                "patches/sys-kernel/x.patch",
                "postsync.d/90-hook",
            ):
                k = f"file:{(ctx.portage_dst / rel).as_posix()}"
                self.assertIn(k, eff_by_key, f"PortageProvider missing FileEffect for {rel}")
            hook_eff = eff_by_key[f"file:{(ctx.portage_dst / 'postsync.d/90-hook').as_posix()}"]
            self.assertEqual(hook_eff.mode, 0o755)
            self.assertEqual(hook_eff.payload, b"#!/bin/sh\necho cordisbox:2222\n")

            # Apply via PortageProvider.apply
            hrun = _make_hermetic_portage_run(ctx.portage_dst)
            with mock.patch.object(system, "run", side_effect=hrun):
                changed1, _ = _quiet(prov.apply, ctx, spec, dry_run=False)
            self.assertTrue(changed1)
            self.assertEqual((ctx.portage_dst / "env/no-mold-lto.conf").read_text(encoding="utf-8"), 'CFLAGS="-O2 -pipe"\n')
            self.assertEqual((ctx.portage_dst / "package.env/sunshine").read_text(encoding="utf-8"), "net-misc/sunshine no-mold-lto.conf\n")
            self.assertEqual((ctx.portage_dst / "sets.conf").read_text(encoding="utf-8"), "[locezos]\nclass = portage.sets.files.StaticFileSet\n")
            self.assertEqual((ctx.portage_dst / "patches/sys-kernel/x.patch").read_text(encoding="utf-8"), "--- a/x\n+++ b/x\n")
            hook_dst = ctx.portage_dst / "postsync.d/90-hook"
            self.assertEqual(hook_dst.read_text(encoding="utf-8"), "#!/bin/sh\necho cordisbox:2222\n")
            self.assertEqual(stat.S_IMODE(hook_dst.stat().st_mode), 0o755)
            src_hook_dst = ctx.portage_dst / "postsync.d/91-src-hook"
            self.assertEqual(src_hook_dst.read_text(encoding="utf-8"), "#!/bin/sh\necho src-cordisbox:2222\n")
            self.assertEqual(stat.S_IMODE(src_hook_dst.stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE((ctx.portage_dst / "sets.conf").stat().st_mode), 0o644)
            self.assertEqual(prov.plan(ctx, spec), [])

            # Unified effects.json recorded all 5 files
            lpath = kernel.resolve_ledger_path(ctx)
            ledger1 = kernel.load_ledger(lpath)
            for rel in ("env/no-mold-lto.conf", "package.env/sunshine", "sets.conf", "patches/sys-kernel/x.patch", "postsync.d/90-hook"):
                self.assertIn(f"file:/etc/portage/{rel}", ledger1)

            # Hand-edit package.env/sunshine, then drop all 5 from host.toml!
            (ctx.portage_dst / "package.env/sunshine").write_text("# hand-edited locally\n", encoding="utf-8")
            (hdir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n', encoding="utf-8")
            spec2 = system.resolve_host(ctx, "cordisbox")

            # Dry-run shows PRUNE for the 4 untouched files + KEEP_MODIFIED for sunshine without mutating disk
            plan2 = prov.plan(ctx, spec2)
            for pruned in ("env/no-mold-lto.conf", "sets.conf", "patches/sys-kernel/x.patch", "postsync.d/90-hook"):
                self.assertIn(f"[PRUNE] {ctx.portage_dst / pruned}", plan2)
            self.assertIn(f"[KEEP_MODIFIED] {ctx.portage_dst / 'package.env/sunshine'}", plan2)
            self.assertTrue(hook_dst.is_file())

            with mock.patch.object(system, "run", side_effect=hrun):
                changed2, out2 = _quiet(prov.apply, ctx, spec2, dry_run=False)
            self.assertTrue(changed2)
            self.assertIn("[KEEP_MODIFIED]", out2)
            for pruned in ("env/no-mold-lto.conf", "sets.conf", "patches/sys-kernel/x.patch", "postsync.d/90-hook"):
                self.assertFalse((ctx.portage_dst / pruned).exists(), f"{pruned} should be pruned")
            # Empty dirs cleaned up!
            for empty_d in ("env", "patches", "postsync.d"):
                self.assertFalse((ctx.portage_dst / empty_d).exists(), f"empty dir {empty_d} should be pruned")
            # Hand-edited file preserved!
            self.assertEqual((ctx.portage_dst / "package.env/sunshine").read_text(encoding="utf-8"), "# hand-edited locally\n")
            ledger2 = kernel.load_ledger(lpath)
            self.assertNotIn("file:/etc/portage/postsync.d/90-hook", ledger2)
            self.assertIn("file:/etc/portage/package.env/sunshine", ledger2)

    def test_extra_fhs_roots_boot_loader_and_usr_local_convergence_empty_dirs_and_keep_modified(self) -> None:
        with _with_umask(0o000), tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            c1_toml = (
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                '[network]\nssh_port = 2222\n\n'
                '[files."/boot/loader/loader.conf"]\ncontent = "default @saved\\ntimeout 3\\n"\n\n'
                '[files."/boot/loader/entries/locezos.conf.tmpl"]\ncontent = "title $host\\n"\n\n'
                '[files."/usr/local/bin/mytool"]\ncontent = "#!/bin/sh\\necho tool\\n"\nmode = "0755"\n\n'
                '[files."/usr/local/share/custom/readme.txt"]\ncontent = "hello\\n"\n'
            )
            ctx, hdir, etc_root, fhs_roots = _make_cordis_env(base, toml_text=c1_toml)
            # Seed unmanaged files in extra roots
            (fhs_roots["/boot/loader"] / "random-seed").write_bytes(b"unmanaged-seed")
            (fhs_roots["/usr/local"] / "unmanaged.txt").write_text("keep\n", encoding="utf-8")

            spec1 = system.resolve_host(ctx, "cordisbox")
            changed1, _ = _quiet(
                layers._reconcile_etc, ctx, spec1, dry_run=False, etc_root=etc_root, fhs_roots=fhs_roots, run_hooks=False
            )
            self.assertTrue(changed1)
            loader_dst = fhs_roots["/boot/loader"] / "loader.conf"
            entry_dst = fhs_roots["/boot/loader"] / "entries" / "locezos.conf"
            mytool_dst = fhs_roots["/usr/local"] / "bin" / "mytool"
            readme_dst = fhs_roots["/usr/local"] / "share" / "custom" / "readme.txt"

            self.assertEqual(loader_dst.read_text(encoding="utf-8"), "default @saved\ntimeout 3\n")
            self.assertEqual(stat.S_IMODE(loader_dst.stat().st_mode), 0o644)
            self.assertEqual(entry_dst.read_text(encoding="utf-8"), "title cordisbox\n")
            self.assertEqual(mytool_dst.read_text(encoding="utf-8"), "#!/bin/sh\necho tool\n")
            self.assertEqual(stat.S_IMODE(mytool_dst.stat().st_mode), 0o755)
            self.assertEqual(readme_dst.read_text(encoding="utf-8"), "hello\n")

            # Tracked in effects.json (NOT managed-etc.json) & idempotent on re-plan
            lpath = kernel.resolve_ledger_path(ctx)
            ledger1 = kernel.load_ledger(lpath)
            self.assertIn("file:/boot/loader/loader.conf", ledger1)
            self.assertIn("file:/boot/loader/entries/locezos.conf", ledger1)
            self.assertIn("file:/usr/local/bin/mytool", ledger1)
            self.assertEqual(layers.plan_etc(ctx, spec1, etc_root=etc_root, fhs_roots=fhs_roots), [])

            # Hand-edit /usr/local/bin/mytool, then remove all [files] from host.toml
            mytool_dst.write_text("#!/bin/sh\necho local-edit\n", encoding="utf-8")
            (hdir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n', encoding="utf-8")
            spec2 = system.resolve_host(ctx, "cordisbox")

            # Dry-run leaves disk and effects.json untouched
            pre_ledger = lpath.read_bytes()
            dry_chg, dry_out = _quiet(
                layers._reconcile_etc, ctx, spec2, dry_run=True, etc_root=etc_root, fhs_roots=fhs_roots, run_hooks=False
            )
            self.assertTrue(dry_chg)
            self.assertIn(f"[PRUNE] {loader_dst}", dry_out)
            self.assertIn(f"[KEEP]  {mytool_dst}", dry_out)
            self.assertTrue(loader_dst.is_file())
            self.assertEqual(lpath.read_bytes(), pre_ledger)

            # Real reconcile prunes untouched files + empty parent dirs, keeps modified mytool & unmanaged files!
            chg2, out2 = _quiet(
                layers._reconcile_etc, ctx, spec2, dry_run=False, etc_root=etc_root, fhs_roots=fhs_roots, run_hooks=False
            )
            self.assertTrue(chg2)
            self.assertIn(f"[KEEP]  {mytool_dst}", out2)
            self.assertFalse(loader_dst.exists())
            self.assertFalse(entry_dst.exists())
            self.assertFalse((fhs_roots["/boot/loader"] / "entries").exists())
            self.assertFalse(readme_dst.exists())
            self.assertFalse((fhs_roots["/usr/local"] / "share").exists())
            # Root dirs themselves and unmanaged files are NEVER removed!
            self.assertEqual((fhs_roots["/boot/loader"] / "random-seed").read_bytes(), b"unmanaged-seed")
            self.assertEqual((fhs_roots["/usr/local"] / "unmanaged.txt").read_text(encoding="utf-8"), "keep\n")
            self.assertEqual(mytool_dst.read_text(encoding="utf-8"), "#!/bin/sh\necho local-edit\n")

            # Ledger pruned removed entries and preserved KEEP_MODIFIED hash for mytool
            ledger2 = kernel.load_ledger(lpath)
            self.assertNotIn("file:/boot/loader/loader.conf", ledger2)
            self.assertNotIn("file:/boot/loader/entries/locezos.conf", ledger2)
            self.assertNotIn("file:/usr/local/share/custom/readme.txt", ledger2)
            self.assertIn("file:/usr/local/bin/mytool", ledger2)

    def test_fhs_allowlist_zz_autounmask_cross_section_and_compiled_portage_rejections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _, _ = _make_cordis_env(base, toml_text='[host]\narch = "amd64"\nmixins = ["base"]\n')

            # 1. Non-allowlisted / malformed paths rejected by is_allowed_fhs_path, lint & compile
            for bad_path in (
                "/proc/sys/kernel/hostname",
                "/sys/class/net/eth0",
                "/dev/null",
                "/tmp/pwn",
                "/root/.bashrc",
                "/home/alice/.profile",
                "/etc/../root/x",
                "/etc",
                "/boot/loader",
                "/usr/local",
                "/etc/foo/",
                "/etc//foo",
                "etc/relative",
                "/etc/portage",
            ):
                if bad_path != "/etc/portage":
                    self.assertIsNone(grimoire.is_allowed_fhs_path(bad_path), f"unexpectedly allowed {bad_path!r}")
                dm = {"host": {"arch": "amd64", "mixins": ["base"]}, "files": {bad_path: {"content": "x\n"}}}
                self.assertTrue(any(s == "ERROR" for s, _ in grimoire.lint_unified_manifest(dm)), f"lint missed {bad_path!r}")
                with self.assertRaises(ValueError, msg=f"compile accepted {bad_path!r}"):
                    grimoire.compile_host_manifest(ctx, "cordisbox", dm)

            # 2. zz-autounmask rejected via [etc] and [files] (including .tmpl)
            for bad_dm in (
                {"host": {"arch": "amd64"}, "etc": {"portage/package.accept_keywords/zz-autounmask": "a/b ~amd64\n"}},
                {"host": {"arch": "amd64"}, "etc": {"portage/package.use/zz-autounmask.tmpl": "a/b foo\n"}},
                {"host": {"arch": "amd64"}, "files": {"/etc/portage/package.use/zz-autounmask": "a/b foo\n"}},
            ):
                self.assertTrue(any(s == "ERROR" and "zz-autounmask" in m for s, m in grimoire.lint_unified_manifest(bad_dm)))
                with self.assertRaises(ValueError):
                    grimoire.compile_host_manifest(ctx, "cordisbox", bad_dm)

            # 3. Cross-section [etc] + [files] collisions (exact and via .tmpl)
            for col_dm in (
                {"host": {"arch": "amd64"}, "etc": {"foo": "a\n"}, "files": {"/etc/foo": "b\n"}},
                {"host": {"arch": "amd64"}, "etc": {"foo.tmpl": "a\n"}, "files": {"/etc/foo": "b\n"}},
                {"host": {"arch": "amd64"}, "etc": {"portage/sets.conf": "a\n"}, "files": {"/etc/portage/sets.conf": "b\n"}},
            ):
                self.assertTrue(any(s == "ERROR" and "collision" in m for s, m in grimoire.lint_unified_manifest(col_dm)))
                with self.assertRaises(ValueError):
                    grimoire.compile_host_manifest(ctx, "cordisbox", col_dm)

            # 4. Collisions with [portage]-compiled files (including .tmpl)
            for pt_col in (
                {"host": {"arch": "amd64"}, "etc": {"portage/make.conf": "X=1\n"}},
                {"host": {"arch": "amd64"}, "etc": {"portage/make.conf.tmpl": "X=1\n"}},
                {"host": {"arch": "amd64"}, "files": {"/etc/portage/make.conf": "X=1\n"}},
                {"host": {"arch": "amd64", "mixins": ["binpkg"]}, "etc": {"portage/binrepos.conf/gentoo.conf": "x\n"}},
                {"host": {"arch": "amd64"}, "portage": {"overlays": {"guru": "https://example.invalid/g.git"}}, "files": {"/etc/portage/repos.conf/guru.conf.tmpl": "x\n"}},
                {"host": {"arch": "amd64"}, "portage": {"keywords": {"app-misc/x": "~amd64"}}, "etc": {"portage/package.accept_keywords/00-overlays": "x\n"}},
            ):
                self.assertTrue(any(s == "ERROR" and "already compiled by [portage]" in m for s, m in grimoire.lint_unified_manifest(pt_col)))
                with self.assertRaises(ValueError):
                    grimoire.compile_host_manifest(ctx, "cordisbox", pt_col)

            # 5. Reserved repo with "local", crossdev shell injection & duplicate hardware/make_defaults WARN
            for res_repo in ("gentoo", "DEFAULT", "locezos"):
                dm_ov = {"host": {"arch": "amd64"}, "portage": {"overlays": {res_repo: "local"}}}
                self.assertTrue(any(s == "ERROR" for s, _ in grimoire.lint_unified_manifest(dm_ov, reserved_repos=ctx.reserved_repos)))
                with self.assertRaises(ValueError):
                    grimoire.compile_host_manifest(ctx, "cordisbox", dm_ov)

            for bad_cd in ("--target x; rm -rf /", "--target x | id", "$(whoami)", "`id`", "--target x > /tmp/a", "   ", "a\nb"):
                dm_cd = {"host": {"arch": "amd64"}, "portage": {"crossdev": [bad_cd]}}
                self.assertTrue(any(s == "ERROR" and "crossdev" in m for s, m in grimoire.lint_unified_manifest(dm_cd)))
                with self.assertRaises(ValueError):
                    grimoire.compile_host_manifest(ctx, "cordisbox", dm_cd)

            dm_dup_hw = {
                "host": {"arch": "amd64"},
                "hardware": {"cpu_flags": ["aes"], "video_cards": ["amdgpu"]},
                "portage": {"make_defaults": {"CPU_FLAGS_X86": "-* aes", "VIDEO_CARDS": "-* amdgpu"}},
            }
            hw_issues = grimoire.lint_unified_manifest(dm_dup_hw)
            self.assertEqual([s for s, _ in hw_issues], ["WARN", "WARN"])
            self.assertTrue(any("CPU_FLAGS_X86" in m and "duplicates [hardware].cpu_flags" in m for _, m in hw_issues))
            self.assertTrue(any("VIDEO_CARDS" in m and "duplicates [hardware].video_cards" in m for _, m in hw_issues))

    def test_local_crossdev_overlay_weave_crossdev_and_host_draft_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _, _ = _make_cordis_env(
                base,
                toml_text=(
                    '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                    '[portage]\npackages = ["app-editors/neovim"]\n'
                    'crossdev = ["--target aarch64-unknown-linux-gnu -s4", "--target x86_64-w64-mingw32 -s4"]\n\n'
                    '[portage.overlays]\ncrossdev = "local"\n\n'
                    '[files."/boot/loader/loader.conf"]\ncontent = "timeout 3\\n"\n\n'
                    '[files."/usr/local/bin/mytool"]\nsource = "assets/mytool.sh"\nmode = "0755"\n'
                ),
            )
            (hdir / "assets").mkdir()
            (hdir / "assets" / "mytool.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")

            data = grimoire.load_host_toml(hdir)
            self.assertEqual(grimoire.lint_unified_manifest(data, reserved_repos=ctx.reserved_repos, host_dir=hdir), [])
            compiled = grimoire.compile_host_manifest(ctx, "cordisbox", data)

            # Local overlay compiles location without sync-uri / sync-type / auto-sync
            cd_conf = compiled.portage_files["repos.conf/crossdev.conf"].decode("utf-8")
            self.assertIn("[crossdev]\nlocation = /var/db/repos/crossdev\n", cd_conf)
            self.assertNotIn("sync-uri", cd_conf)
            self.assertNotIn("sync-type", cd_conf)
            self.assertNotIn("auto-sync", cd_conf)
            self.assertEqual(compiled.crossdev, ("--target aarch64-unknown-linux-gnu -s4", "--target x86_64-w64-mingw32 -s4"))

            # `weave crossdev --dry-run` invokes crossdev --show-target-cfg without sudo
            calls: list[tuple[list[str], bool]] = []
            with mock.patch.object(system, "run", side_effect=lambda cmd, sudo=False, **_kw: calls.append((cmd, sudo))):
                _quiet(
                    packages.cmd_weave,
                    ctx,
                    argparse.Namespace(host="cordisbox", scope="crossdev", dry_run=True, bloom=False, sync=False, yes=False),
                )
            self.assertEqual(
                calls,
                [
                    (["crossdev", "--show-target-cfg", "--target", "aarch64-unknown-linux-gnu", "-s4"], False),
                    (["crossdev", "--show-target-cfg", "--target", "x86_64-w64-mingw32", "-s4"], False),
                ],
            )

            # HostDraft CRUD preserves [files], [portage].crossdev & local overlay without creating legacy files
            spec = system.resolve_host(ctx, "cordisbox")
            self.assertEqual(mix_ops.declared_overlays(spec)["crossdev"][:2], ("local", "local"))
            d = draft.HostDraft.load(ctx, spec)
            self.assertEqual(d.overlays["crossdev"], ("local", "local"))
            d.toggle_mixin("tools")
            d.add_host_package("app-misc/jq")
            d.add_overlay("my-local", "local", "local")
            d.set_ssh_port("2222")
            res, _ = _quiet(d.commit, ctx, spec)
            self.assertEqual(res["new_overlays"], [])  # local overlays never queued for remote sync!
            self.assertFalse((ctx.garden_root / "profiles" / "hosts" / "cordisbox").exists())

            after = grimoire.load_host_toml(hdir)
            self.assertEqual(after["files"], data["files"])
            self.assertEqual(after["portage"]["crossdev"], data["portage"]["crossdev"])
            self.assertEqual(after["portage"]["overlays"], {"crossdev": "local", "my-local": "local"})
            self.assertEqual(grimoire.lint_unified_manifest(after, reserved_repos=ctx.reserved_repos, host_dir=hdir), [])

            # Removing a local overlay via HostDraft still preserves [files] and [portage].crossdev
            d2 = draft.HostDraft.load(ctx, system.resolve_host(ctx, "cordisbox"))
            d2.remove_overlay("my-local")
            _quiet(d2.commit, ctx, system.resolve_host(ctx, "cordisbox"))
            after2 = grimoire.load_host_toml(hdir)
            self.assertEqual(after2["files"], data["files"])
            self.assertEqual(after2["portage"]["crossdev"], data["portage"]["crossdev"])
            self.assertEqual(after2["portage"]["overlays"], {"crossdev": "local"})

    def test_amber_export_bouquet_sanitizes_files_source_and_enforces_privacy_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir, _, _ = _make_cordis_env(
                base,
                split=True,
                toml_text=(
                    '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                    '[files."/boot/loader/loader.conf"]\ncontent = "timeout 3\\n"\n\n'
                    '[files."/usr/local/bin/mytool"]\nsource = "assets/mytool.sh"\nmode = "0755"\n\n'
                    '[files."/usr/local/etc/tls.key"]\ncontent = "should-be-stripped\\n"\n\n'
                    '[files."/usr/local/bin/sym"]\nsource = "assets/sym.sh"\n'
                ),
            )
            assets = hdir / "assets"
            assets.mkdir()
            tool_src = assets / "mytool.sh"
            tool_src.write_text("#!/bin/sh\necho public-tool\n", encoding="utf-8")
            tool_src.chmod(0o755)
            outside = base / "outside.sh"
            outside.write_text("outside\n", encoding="utf-8")
            (assets / "sym.sh").symlink_to(outside)

            spec = system.resolve_host(ctx, "cordisbox")
            d1 = amber.host_recipe_digest(spec)
            tool_src.write_text("#!/bin/sh\necho public-tool-v2\n", encoding="utf-8")
            self.assertNotEqual(amber.host_recipe_digest(spec), d1)

            # Clean export (dir + tar.gz) copies safe [files] source, strips sensitive .key & symlink source
            dest_dir = base / "out_dir"
            res_dir = amber.export_bouquet(ctx, spec, dest_dir)
            self.assertIn("hosts/cordisbox/assets/mytool.sh", res_dir["files"])
            self.assertIn("/usr/local/etc/tls.key", res_dir["excluded"])
            self.assertIn("assets/sym.sh", res_dir["excluded"])
            exported_toml = tomllib.loads((dest_dir / "hosts/cordisbox/host.toml").read_text(encoding="utf-8"))
            self.assertIn("/usr/local/bin/mytool", exported_toml["files"])
            self.assertIn("/boot/loader/loader.conf", exported_toml["files"])
            self.assertNotIn("/usr/local/etc/tls.key", exported_toml["files"])
            self.assertNotIn("/usr/local/bin/sym", exported_toml["files"])

            dest_tar = base / "out.tar.gz"
            amber.export_bouquet(ctx, spec, dest_tar)
            with tarfile.open(dest_tar, "r:gz") as tf:
                names = tf.getnames()
            self.assertIn("cordisbox-bouquet/hosts/cordisbox/assets/mytool.sh", names)

            # Inject privacy leak inside [files] source -> caught by lint_repo AND refused by export_bouquet with 0 leftovers!
            tool_src.write_text("#!/bin/sh\nLAN=192.168.10.5\n", encoding="utf-8")
            lint_issues = mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False)
            self.assertTrue(any(s == "WARN" and "assets/mytool.sh" in loc and "RFC1918" in msg for s, loc, msg in lint_issues))
            leak_out = base / "leak_out"
            leak_out.mkdir()
            with self.assertRaisesRegex(ValueError, "privacy guard refused bouquet export"):
                amber.export_bouquet(ctx, spec, leak_out / "bad.tar.gz")
            self.assertEqual(list(leak_out.iterdir()), [])

    def test_distill_legacy_host_and_prune_roundtrip_portage_extras_local_crossdev_and_incremental_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "workbox", arch="amd64", split=True)
            pdir = ctx.garden_root / "profiles" / "hosts" / "workbox"
            hdir = ctx.garden_root / "hosts" / "workbox"

            # Incremental INPUT_DEVICES="wacom" (no -*), CPU_FLAGS_X86="-* aes avx2", VIDEO_CARDS="-* amdgpu"
            (pdir / "make.defaults").write_text(
                'CPU_FLAGS_X86="-* aes avx2"\nVIDEO_CARDS="-* amdgpu"\nINPUT_DEVICES="wacom"\n',
                encoding="utf-8",
            )
            (hdir / "repos.conf").mkdir()
            (hdir / "repos.conf" / "crossdev.conf").write_text(
                "[crossdev]\nlocation = /var/db/repos/crossdev\npriority = 10\nmasters = gentoo\nauto-sync = no\n",
                encoding="utf-8",
            )
            (hdir / "crossdev.targets").write_text(
                "# Cross toolchains\n--target aarch64-unknown-linux-gnu -s4\n",
                encoding="utf-8",
            )
            (hdir / "sets.conf").write_text("[custom]\nclass = portage.sets.files.StaticFileSet\n", encoding="utf-8")
            (hdir / "env").mkdir()
            (hdir / "env" / "no-mold-lto.conf").write_text('CFLAGS="-O2 -pipe"\n', encoding="utf-8")
            (hdir / "env" / "big-env.conf").write_text("\n".join(f"# line {i}" for i in range(18)) + "\nCFLAGS=\"-O2\"\n", encoding="utf-8")
            (hdir / "package.env").mkdir()
            (hdir / "package.env" / "sunshine").write_text("net-misc/sunshine no-mold-lto.conf\n", encoding="utf-8")
            (hdir / "package.accept_keywords").mkdir()
            (hdir / "package.accept_keywords" / "zz-autounmask").write_text("app-misc/foo ~amd64\n", encoding="utf-8")
            (hdir / "veil.pub").write_text("age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p\n", encoding="utf-8")

            distilled = grimoire.distill_legacy_host(ctx, "workbox")
            self.assertEqual(grimoire.lint_unified_manifest(distilled, reserved_repos=ctx.reserved_repos, host_dir=hdir), [])
            self.assertEqual(distilled["hardware"]["cpu_flags"], ["aes", "avx2"])
            self.assertEqual(distilled["hardware"]["video_cards"], ["amdgpu"])
            self.assertNotIn("input_devices", distilled["hardware"])
            self.assertEqual(distilled["portage"]["make_defaults"]["INPUT_DEVICES"], "wacom")
            self.assertEqual(distilled["portage"]["overlays"]["crossdev"], "local")
            self.assertEqual(distilled["portage"]["crossdev"], ["--target aarch64-unknown-linux-gnu -s4"])
            self.assertEqual(distilled["etc"]["portage/sets.conf"], {"content": "[custom]\nclass = portage.sets.files.StaticFileSet\n"})
            self.assertEqual(distilled["etc"]["portage/env/no-mold-lto.conf"], {"content": 'CFLAGS="-O2 -pipe"\n'})
            self.assertEqual(distilled["etc"]["portage/env/big-env.conf"], {"source": "env/big-env.conf"})
            self.assertEqual(distilled["etc"]["portage/package.env/sunshine"], {"content": "net-misc/sunshine no-mold-lto.conf\n"})

            # Compiled artifacts preserve exact semantics
            compiled = grimoire.compile_host_manifest(ctx, "workbox", distilled)
            md = compiled.profile_files["make.defaults"].decode("utf-8")
            self.assertIn('CPU_FLAGS_X86="-* aes avx2"', md)
            self.assertIn('VIDEO_CARDS="-* amdgpu"', md)
            self.assertIn('INPUT_DEVICES="wacom"', md)
            self.assertNotIn('INPUT_DEVICES="-*', md)
            self.assertIn("[crossdev]\nlocation = /var/db/repos/crossdev\n", compiled.portage_files["repos.conf/crossdev.conf"].decode("utf-8"))
            self.assertNotIn("sync-uri", compiled.portage_files["repos.conf/crossdev.conf"].decode("utf-8"))
            self.assertIn("env/no-mold-lto.conf", compiled.portage_files)
            self.assertIn("env/big-env.conf", compiled.portage_files)
            self.assertIn("package.env/sunshine", compiled.portage_files)
            self.assertIn("sets.conf", compiled.portage_files)

            # Write host.toml + _prune_legacy_host_files
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(distilled), encoding="utf-8")
            grimoire._prune_legacy_host_files(ctx, "workbox", distilled)

            # Inlined & distilled legacy files pruned; sourced file & zz-autounmask & veil.pub preserved!
            self.assertFalse(pdir.exists())
            for gone in ("sets.conf", "crossdev.targets", "repos.conf", "env/no-mold-lto.conf", "package.env"):
                self.assertFalse((hdir / gone).exists(), f"{gone} should have been pruned")
            self.assertTrue((hdir / "env" / "big-env.conf").is_file())
            self.assertTrue((hdir / "package.accept_keywords" / "zz-autounmask").is_file())
            self.assertTrue((hdir / "veil.pub").is_file())
            self.assertTrue(grimoire.is_unified_host(hdir))
            self.assertEqual(grimoire.distill_legacy_host(ctx, "workbox"), distilled)

    def test_files_etc_override_precedence_matches_build_host_fibers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # [files."/etc/hostname"] must override [system].hostname consistently in BOTH build_host_fibers & plan_etc
            ctx1, _, etc1, fhs1 = _make_cordis_env(
                base / "override",
                toml_text=(
                    '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                    '[system]\nhostname = "cordisbox"\n\n'
                    '[files."/etc/hostname"]\ncontent = "custom-fqdn.example\\n"\n'
                ),
            )
            spec1 = system.resolve_host(ctx1, "cordisbox")
            fctx1 = layers.build_host_fibers(ctx1, spec1, etc_root=etc1, fhs_roots=fhs1)
            fiber_hn = next(e for e in fctx1.effects("file") if e.rel == "hostname")
            plan_hn = next(d for d in layers.plan_etc(ctx1, spec1, etc_root=etc1, fhs_roots=fhs1) if d.dst.name == "hostname")
            self.assertEqual(fiber_hn.payload, b"custom-fqdn.example\n")
            self.assertEqual(plan_hn.content, b"custom-fqdn.example\n")

    def test_removed_last_extra_fhs_clears_stale_ledger_after_manual_unlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # Removing the last [files] entry after manual unlink must still clear stale effects.json entry
            ctx2, hdir2, etc2, fhs2 = _make_cordis_env(
                base / "stale",
                toml_text=(
                    '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                    '[files."/usr/local/bin/ephemeral"]\ncontent = "hi\\n"\nmode = "0755"\n'
                ),
            )
            _quiet(layers._reconcile_etc, ctx2, system.resolve_host(ctx2, "cordisbox"), dry_run=False, etc_root=etc2, fhs_roots=fhs2, run_hooks=False)
            (fhs2["/usr/local"] / "bin" / "ephemeral").unlink()
            (hdir2 / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n', encoding="utf-8")
            _quiet(layers._reconcile_etc, ctx2, system.resolve_host(ctx2, "cordisbox"), dry_run=False, etc_root=etc2, fhs_roots=fhs2, run_hooks=False)
            self.assertNotIn("file:/usr/local/bin/ephemeral", kernel.load_ledger(kernel.resolve_ledger_path(ctx2)))


if __name__ == "__main__":
    unittest.main()
