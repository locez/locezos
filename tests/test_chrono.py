"""Hermetic unit, round-trip & security tests for src/locezos/chrono.py."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from locezos import chrono, cli, layers, packages, portage, system
from locezos.context import Context, HostSpec

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
from helpers import make_host_ctx


def _setup_chrono_env(base: Path, *, host: str = "mybox", split: bool = True) -> tuple[Context, HostSpec, Path, Path]:
    ctx_base = make_host_ctx(base, host=host, arch="amd64", split=split)
    etc_root = base / "etc"
    etc_root.mkdir(parents=True, exist_ok=True)
    portage_dst = base / "etc_portage"
    portage_dst.mkdir(parents=True, exist_ok=True)
    manifest = base / "state" / "managed-etc.json"
    rings_dir = base / "state" / "rings"
    ctx = Context(
        ctx_base.framework_root,
        ctx_base.garden_root,
        portage_dst=portage_dst,
        world_file=base / "state" / "world",
        kernel_link=base / "usr_src_linux",
        kernel_dotconfig=base / "usr_src_linux" / ".config",
        proc_config_gz=base / "proc_config.gz",
        etc_manifest_path=manifest,
    )
    return ctx, system.resolve_host(ctx, host), etc_root, rings_dir


def _deploy_etc_file(etc_root: Path, rel: str, content: bytes, mode: int) -> Path:
    dst = etc_root / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.unlink(missing_ok=True)
    dst.write_bytes(content)
    os.chmod(dst, mode)
    return dst


def _seed_host_etc(ctx: Context, spec: HostSpec, etc_root: Path, files: dict[str, tuple[bytes, int]]) -> dict[str, str]:
    for rel, (data, mode) in files.items():
        src = spec.host_dir / "etc" / rel
        src.parent.mkdir(parents=True, exist_ok=True)
        src.unlink(missing_ok=True)
        src.write_bytes(data)
        os.chmod(src, mode)
        _deploy_etc_file(etc_root, rel, data, mode)
    manifest = {rel: hashlib.sha256(data).hexdigest() for rel, (data, _) in files.items()}
    layers.save_etc_manifest(ctx.etc_manifest_path, manifest, sudo=False)
    return manifest


class TestBloomAutoRingAndWeaveIntegration(unittest.TestCase):
    def test_retired_awaken_seal_and_check_handlers_removed(self) -> None:
        for attr in ("cmd_awaken", "build_awaken_plan", "print_awaken_plan", "cmd_rewind"):
            self.assertFalse(hasattr(chrono, attr), f"retired symbol chrono.{attr} still present")
        for attr in ("cmd_seal", "cmd_check"):
            self.assertFalse(hasattr(packages, attr), f"retired symbol packages.{attr} still present")
        self.assertTrue(callable(chrono.cmd_rollback))
        self.assertTrue(callable(chrono.next_ring_id))

    def test_bloom_auto_records_ring_no_ring_and_weave_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx, spec, etc_root, rings_dir = _setup_chrono_env(Path(tmp))
            _seed_host_etc(ctx, spec, etc_root, {"demo.conf": (b"v1\n", 0o644)})

            fake_layers = (
                layers.Layer("portage", lambda _ctx, _spec, *, dry_run, explicit=False: True),
                layers.Layer("etc", lambda _ctx, _spec, *, dry_run, explicit=False: False),
            )
            fake_map = {l.name: l for l in fake_layers}
            noop_layers = (layers.Layer("portage", lambda _ctx, _spec, *, dry_run, explicit=False: False),)

            # 1. bloom --dry-run --weave never records a Ring and previews weave cleanly
            buf_dry = io.StringIO()
            with (
                mock.patch.object(layers, "LAYERS", fake_layers),
                mock.patch.object(layers, "LAYER_MAP", fake_map),
                mock.patch.object(packages, "run_weave") as m_weave,
                contextlib.redirect_stdout(buf_dry),
            ):
                packages.cmd_bloom(ctx, argparse.Namespace(host="mybox", target="all", dry_run=True, diff=False, no_ring=False, note="dry", weave=True, yes=True, rings_dir=rings_dir, etc_root=etc_root))
            m_weave.assert_not_called()
            self.assertEqual(chrono.list_rings(rings_dir), [])
            self.assertIn("[WEAVE]", buf_dry.getvalue())

            # 2. bloom with no changes does NOT record a Ring
            with (
                mock.patch.object(layers, "LAYERS", noop_layers),
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, set(), [])),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                packages.cmd_bloom(ctx, argparse.Namespace(host="mybox", target="all", dry_run=False, diff=False, no_ring=False, note=None, weave=False, yes=False, rings_dir=rings_dir, etc_root=etc_root))
            self.assertEqual(chrono.list_rings(rings_dir), [])

            # 3. bloom single layer (target='portage') does NOT record a Ring
            with (
                mock.patch.object(layers, "LAYERS", fake_layers),
                mock.patch.object(layers, "LAYER_MAP", fake_map),
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, set(), [])),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                packages.cmd_bloom(ctx, argparse.Namespace(host="mybox", target="portage", dry_run=False, diff=False, no_ring=False, note=None, weave=False, yes=False, rings_dir=rings_dir, etc_root=etc_root))
            self.assertEqual(chrono.list_rings(rings_dir), [])

            # 4. bloom --no-ring skips recording Ring even when target='all' changed
            with (
                mock.patch.object(layers, "LAYERS", fake_layers),
                mock.patch.object(layers, "LAYER_MAP", fake_map),
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, set(), [])),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                packages.cmd_bloom(ctx, argparse.Namespace(host="mybox", target="all", dry_run=False, diff=False, no_ring=True, note="skip", weave=False, yes=False, rings_dir=rings_dir, etc_root=etc_root))
            self.assertEqual(chrono.list_rings(rings_dir), [])

            # 5. bloom (default all, changed) auto-records Ring #1 with storage snapshot hook + --note + --weave
            buf_apply = io.StringIO()
            with (
                mock.patch.object(layers, "LAYERS", fake_layers),
                mock.patch.object(layers, "LAYER_MAP", fake_map),
                mock.patch.object(chrono, "maybe_create_storage_snapshot", return_value="snapper:77") as m_snap,
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, set(), [])),
                mock.patch.object(packages, "run_weave") as m_weave,
                contextlib.redirect_stdout(buf_apply),
            ):
                packages.cmd_bloom(ctx, argparse.Namespace(host="mybox", target="all", dry_run=False, diff=False, no_ring=False, note="first light", weave=True, yes=True, rings_dir=rings_dir, etc_root=etc_root))
            m_snap.assert_called_once_with(spec, 1, dry_run=False, note="first light")
            m_weave.assert_called_once_with(ctx, spec, scope="profile", sync=False, yes=True, dry_run=False)
            self.assertIn("✿ Recorded Ring #1 (snap=snapper:77)", buf_apply.getvalue())
            r1 = chrono.load_ring(1, rings_dir=rings_dir)
            self.assertEqual(r1["note"], "first light")
            self.assertEqual(r1["btrfs_snapshot"], "snapper:77")

    def test_weave_bloom_flag_and_crossdev_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx, spec, _, _ = _setup_chrono_env(Path(tmp))
            parser = cli.build_parser()

            # 1. weave world --bloom --sync -y calls chrono.bloom_and_record(target='all') before run_weave(scope='world')
            order: list[str] = []
            with (
                mock.patch.object(chrono, "bloom_and_record", side_effect=lambda _c, _s, target="all", **kw: order.append(f"bloom:{target}:dry={kw['dry_run']}") or True) as m_bloom,
                mock.patch.object(packages, "run_weave", side_effect=lambda _c, _s, **kw: order.append(f"weave:{kw['scope']}:sync={kw['sync']}:yes={kw['yes']}:dry={kw['dry_run']}")) as m_weave,
            ):
                packages.cmd_weave(ctx, cli.parse_cli_args(parser, ["--host", "mybox", "weave", "world", "--bloom", "--sync", "-y"]))
            self.assertEqual(order, ["bloom:all:dry=False", "weave:world:sync=True:yes=True:dry=False"])
            m_bloom.assert_called_once()
            m_weave.assert_called_once()

            # 2. weave crossdev with no crossdev.targets prints info cleanly
            buf_empty = io.StringIO()
            with contextlib.redirect_stdout(buf_empty):
                packages.cmd_weave(ctx, cli.parse_cli_args(parser, ["--host", "mybox", "weave", "crossdev", "--dry-run"]))
            self.assertIn("No crossdev targets", buf_empty.getvalue())

            # 3. weave crossdev --dry-run and apply invoke crossdev cleanly (and honor --bloom)
            (spec.host_dir / "crossdev.targets").write_text("-t aarch64-unknown-linux-gnu\n", encoding="utf-8")
            calls: list[tuple[list[str], bool]] = []
            with (
                mock.patch.object(chrono, "bloom_and_record", return_value=True) as m_bloom2,
                mock.patch.object(system, "run", side_effect=lambda cmd, **kw: calls.append((list(cmd), bool(kw.get("sudo", False))))),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                packages.cmd_weave(ctx, cli.parse_cli_args(parser, ["--host", "mybox", "weave", "crossdev", "--dry-run"]))
                packages.cmd_weave(ctx, cli.parse_cli_args(parser, ["--host", "mybox", "weave", "crossdev", "--bloom"]))
            m_bloom2.assert_called_once()
            self.assertEqual(calls, [
                (["crossdev", "--show-target-cfg", "-t", "aarch64-unknown-linux-gnu"], False),
                (["crossdev", "-t", "aarch64-unknown-linux-gnu"], True),
            ])


class TestRingsStoreRewindAndSecurity(unittest.TestCase):
    def test_resolve_rings_dir_and_current_symlink_or_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rdir = Path(tmp) / "custom-rings"
            rdir.mkdir()
            self.assertEqual(chrono.resolve_rings_dir(rdir), rdir)
            with mock.patch.dict(os.environ, {"LOCEZOS_RINGS_DIR": str(rdir)}):
                self.assertEqual(chrono.resolve_rings_dir(), rdir)
            with mock.patch.dict(os.environ, {"LOCEZOS_RINGS_DIR": ""}):
                self.assertEqual(chrono.resolve_rings_dir(), chrono.DEFAULT_RINGS_DIR)

            self.assertIsNone(chrono.current_ring_id(rdir))
            (rdir / "current").write_text("3\n", encoding="utf-8")
            self.assertEqual(chrono.current_ring_id(rdir), 3)
            (rdir / "current").unlink()
            os.symlink("ring-0007.json", rdir / "current")
            self.assertEqual(chrono.current_ring_id(rdir), 7)

    def test_record_diff_rewind_round_trip_umask_independent(self) -> None:
        old_umask = os.umask(0o077)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                ctx, spec, etc_root, rings_dir = _setup_chrono_env(Path(tmp))
                (spec.host_dir / "host.toml").write_text("[network]\nssh_port = 22\n", encoding="utf-8")
                (spec.host_dir / "services").write_text("sshd.service\n-fail2ban.service\n", encoding="utf-8")
                (spec.host_dir / "user-services").write_text("pipewire.service\n", encoding="utf-8")
                _deploy_etc_file(etc_root, "fstab", b"# unmanaged system file\n", 0o644)
                _seed_host_etc(ctx, spec, etc_root, {
                    "app.conf": (b"version=1\n", 0o644),
                    "sudoers.d/90-admin": (b"%wheel ALL=(ALL) ALL\n", 0o440),
                    "profile.d/run.sh": (b"#!/bin/sh\necho v1\n", 0o755),
                })

                with mock.patch.object(portage, "load_profile_and_world", return_value=(None, set(), [])):
                    r1 = chrono.record_ring(ctx, spec, rings_dir=rings_dir, etc_root=etc_root, note="initial bloom", btrfs_snapshot="snapper:10")
                self.assertEqual(r1["id"], 1)
                self.assertEqual(r1["host"], "mybox")
                self.assertEqual(r1["note"], "initial bloom")
                self.assertEqual(r1["btrfs_snapshot"], "snapper:10")
                self.assertTrue(str(r1["created_at"]).endswith("Z"))
                self.assertIn("app-misc/mc", r1["profile_packages"])  # type: ignore[operator]
                self.assertEqual(r1["services"], {"system": ["-fail2ban.service", "sshd.service"], "user": ["pipewire.service"]})
                self.assertNotIn("fstab", r1["etc_snapshot"])  # type: ignore[operator]
                self.assertEqual(r1["etc_snapshot"]["sudoers.d/90-admin"]["mode"], 0o440)  # type: ignore[index]
                self.assertEqual(r1["etc_snapshot"]["profile.d/run.sh"]["mode"], 0o755)  # type: ignore[index]
                self.assertEqual(chrono.current_ring_id(rings_dir), 1)

                # Mutate state for Ring #2: edit app.conf, change script mode, add new.conf & edited.conf, add mixin & host.toml edit
                (spec.prof_dir / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\nlocezos:mixins/base\nlocezos:mixins/tools\nlocezos:mixins/hardening\n", encoding="utf-8")
                (spec.host_dir / "host.toml").write_text("[network]\nssh_port = 2222\n", encoding="utf-8")
                spec2 = system.resolve_host(ctx, "mybox")
                _seed_host_etc(ctx, spec2, etc_root, {
                    "app.conf": (b"version=2\n", 0o644),
                    "sudoers.d/90-admin": (b"%wheel ALL=(ALL) ALL\n", 0o440),
                    "profile.d/run.sh": (b"#!/bin/sh\necho v1\n", 0o644),
                    "new.conf": (b"added-in-ring-2\n", 0o600),
                    "edited.conf": (b"ring-2-original\n", 0o644),
                })
                with mock.patch.object(portage, "load_profile_and_world", return_value=(None, set(), [])):
                    r2 = chrono.record_ring(ctx, spec2, rings_dir=rings_dir, etc_root=etc_root, note="ring 2")
                self.assertEqual(r2["id"], 2)
                self.assertEqual(chrono.current_ring_id(rings_dir), 2)

                # Content-addressed deduplication: identical sudoers.d/90-admin blob shared
                self.assertEqual(r1["etc_snapshot"]["sudoers.d/90-admin"]["sha256"], r2["etc_snapshot"]["sudoers.d/90-admin"]["sha256"])  # type: ignore[index]

                # Diff Ring #1 -> #2 detects mixin, mode change, content change, added etc, services, host.toml
                d = chrono.diff_rings(1, 2, rings_dir=rings_dir)
                self.assertTrue(d["has_changes"])
                self.assertTrue(d["host_toml_changed"])
                self.assertEqual(d["mixins"]["added"], ["hardening"])  # type: ignore[index]
                self.assertEqual(d["etc"]["added"], ["edited.conf", "new.conf"])  # type: ignore[index]
                self.assertEqual(d["etc"]["modified"], ["app.conf", "profile.d/run.sh"])  # type: ignore[index]
                self.assertIn("nftables-load.service", d["services"]["system"]["added"])  # type: ignore[index]

                # User hand-edits edited.conf on disk after Ring #2
                (etc_root / "edited.conf").write_bytes(b"user-hand-edited\n")

                # Dry-run rewind must not mutate disk or current ring
                dry = chrono.rewind_to_ring(ctx, 1, rings_dir=rings_dir, etc_root=etc_root, dry_run=True)
                self.assertEqual(dry["restored"], ["app.conf", "profile.d/run.sh"])
                self.assertEqual(dry["removed"], ["new.conf"])
                self.assertEqual(dry["kept_modified"], ["edited.conf"])
                self.assertEqual((etc_root / "app.conf").read_bytes(), b"version=2\n")
                self.assertTrue((etc_root / "new.conf").is_file())
                self.assertEqual(chrono.current_ring_id(rings_dir), 2)

                # Apply rewind to Ring #1 under strict umask 0077
                res = chrono.rewind_to_ring(ctx, 1, rings_dir=rings_dir, etc_root=etc_root, dry_run=False)
                self.assertEqual(res["from_ring"], 2)
                self.assertEqual(res["to_ring"], 1)
                self.assertEqual((etc_root / "app.conf").read_bytes(), b"version=1\n")
                self.assertEqual(stat.S_IMODE((etc_root / "app.conf").stat().st_mode), 0o644)
                self.assertEqual(stat.S_IMODE((etc_root / "sudoers.d/90-admin").stat().st_mode), 0o440)
                self.assertEqual(stat.S_IMODE((etc_root / "profile.d/run.sh").stat().st_mode), 0o755)
                self.assertFalse((etc_root / "new.conf").exists())
                self.assertEqual((etc_root / "edited.conf").read_bytes(), b"user-hand-edited\n")
                self.assertEqual((etc_root / "fstab").read_bytes(), b"# unmanaged system file\n")
                self.assertEqual(chrono.current_ring_id(rings_dir), 1)

                # managed-etc.json matches Ring #1 exactly
                man = layers.load_etc_manifest(ctx.etc_manifest_path)
                self.assertEqual(sorted(man.keys()), ["app.conf", "profile.d/run.sh", "sudoers.d/90-admin"])
                self.assertEqual(man["app.conf"], r1["etc_snapshot"]["app.conf"]["sha256"])  # type: ignore[index]

                # Idempotence: second rewind to Ring #1 makes zero changes
                res2 = chrono.rewind_to_ring(ctx, 1, rings_dir=rings_dir, etc_root=etc_root)
                self.assertEqual(res2["restored"], [])
                self.assertEqual(res2["removed"], [])

                # Monotonicity: recording after rewind to #1 creates Ring #3 (never overwrites #2!)
                with mock.patch.object(portage, "load_profile_and_world", return_value=(None, set(), [])):
                    r3 = chrono.record_ring(ctx, spec, rings_dir=rings_dir, etc_root=etc_root, note="branch forward")
                self.assertEqual(r3["id"], 3)
                self.assertEqual([r["id"] for r in chrono.list_rings(rings_dir)], [1, 2, 3])
        finally:
            os.umask(old_umask)

    def test_rewind_security_path_traversal_and_blob_integrity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, spec, etc_root, rings_dir = _setup_chrono_env(base)
            _seed_host_etc(ctx, spec, etc_root, {"safe.conf": (b"good\n", 0o644)})
            with mock.patch.object(portage, "load_profile_and_world", return_value=(None, set(), [])):
                r1 = chrono.record_ring(ctx, spec, rings_dir=rings_dir, etc_root=etc_root)
            sha = r1["etc_snapshot"]["safe.conf"]["sha256"]  # type: ignore[index]

            # 1. Path traversal entries in etc_snapshot MUST be rejected before any write
            outside = base / "outside"
            outside.mkdir()
            (outside / "victim").write_text("untouched\n", encoding="utf-8")
            os.symlink(outside, etc_root / "escape_dir")
            for bad_rel in ("../outside/victim", "/tmp/evil", "sub/../../outside/victim", "escape_dir/victim", "bad\x00name"):
                bad_ring = {**r1, "id": 9, "etc_snapshot": {bad_rel: {"sha256": sha, "mode": 0o644}}}
                (rings_dir / "ring-0009.json").write_text(json.dumps(bad_ring), encoding="utf-8")
                with self.assertRaises(ValueError, msg=f"failed to block {bad_rel!r}"):
                    chrono.rewind_to_ring(ctx, 9, rings_dir=rings_dir, etc_root=etc_root)
            self.assertEqual((outside / "victim").read_text(encoding="utf-8"), "untouched\n")

            # 2. Malicious sha256 traversal in ring metadata
            bad_sha_ring = {**r1, "id": 10, "etc_snapshot": {"safe.conf": {"sha256": "../../etc/passwd", "mode": 0o644}}}
            (rings_dir / "ring-0010.json").write_text(json.dumps(bad_sha_ring), encoding="utf-8")
            with self.assertRaises(ValueError):
                chrono.rewind_to_ring(ctx, 10, rings_dir=rings_dir, etc_root=etc_root)

            # 3. Directory conflict at restore destination
            (etc_root / "dir_target").mkdir()
            dir_ring = {**r1, "id": 11, "etc_snapshot": {"dir_target": {"sha256": sha, "mode": 0o644}}}
            (rings_dir / "ring-0011.json").write_text(json.dumps(dir_ring), encoding="utf-8")
            with self.assertRaises(ValueError):
                chrono.rewind_to_ring(ctx, 11, rings_dir=rings_dir, etc_root=etc_root)

            # 4. Corrupted blob aborts pre-flight BEFORE mutating other files!
            _seed_host_etc(ctx, spec, etc_root, {"a.conf": (b"orig-a\n", 0o644), "b.conf": (b"orig-b\n", 0o644)})
            with mock.patch.object(portage, "load_profile_and_world", return_value=(None, set(), [])):
                r_ok = chrono.record_ring(ctx, spec, rings_dir=rings_dir, etc_root=etc_root)
            (etc_root / "a.conf").write_bytes(b"live-a\n")
            bad_blob = rings_dir / "blobs" / r_ok["etc_snapshot"]["b.conf"]["sha256"]  # type: ignore[index]
            bad_blob.write_bytes(b"tampered-blob\n")
            with self.assertRaises(ValueError):
                chrono.rewind_to_ring(ctx, int(r_ok["id"]), rings_dir=rings_dir, etc_root=etc_root)  # type: ignore[arg-type]
            # Pre-flight aborted before touching a.conf!
            self.assertEqual((etc_root / "a.conf").read_bytes(), b"live-a\n")

            # 5. Tampered current ring with traversal entry aborts before any mutation
            bad_cur = {**r1, "id": 12, "etc_snapshot": {"../outside/victim": {"sha256": sha, "mode": 0o644}}}
            (rings_dir / "ring-0012.json").write_text(json.dumps(bad_cur), encoding="utf-8")
            (rings_dir / "current").write_text("12\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                chrono.rewind_to_ring(ctx, 1, rings_dir=rings_dir, etc_root=etc_root)
            self.assertEqual((outside / "victim").read_text(encoding="utf-8"), "untouched\n")

            # 6. Internal symlink replacement does not clobber symlink target & strips setuid bits (mode & 0o755)
            (rings_dir / "current").write_text("1\n", encoding="utf-8")
            _deploy_etc_file(etc_root, "innocent.conf", b"keep-me\n", 0o644)
            (etc_root / "safe.conf").unlink()
            os.symlink(etc_root / "innocent.conf", etc_root / "safe.conf")
            suid_ring = {**r1, "id": 13, "etc_snapshot": {"safe.conf": {"sha256": sha, "mode": 0o4777}}}
            (rings_dir / "ring-0013.json").write_text(json.dumps(suid_ring), encoding="utf-8")
            chrono.rewind_to_ring(ctx, 13, rings_dir=rings_dir, etc_root=etc_root)
            self.assertFalse((etc_root / "safe.conf").is_symlink())
            self.assertEqual((etc_root / "safe.conf").read_bytes(), b"good\n")
            self.assertEqual(stat.S_IMODE((etc_root / "safe.conf").stat().st_mode), 0o755)
            self.assertEqual((etc_root / "innocent.conf").read_bytes(), b"keep-me\n")

            # 7. load_ring rejects bool-ID trap (True == 1), corrupt JSON, and invalid IDs
            (rings_dir / "ring-0014.json").write_text('{"id": true}\n', encoding="utf-8")
            (rings_dir / "ring-0015.json").write_text("{corrupt", encoding="utf-8")
            with self.assertRaises(ValueError):
                chrono.load_ring(14, rings_dir=rings_dir)
            (rings_dir / "ring-0001.json").write_text('{"id": true}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                chrono.load_ring(1, rings_dir=rings_dir)
            with self.assertRaises(ValueError):
                chrono.load_ring(15, rings_dir=rings_dir)
            for bad_id in (0, -2, True):
                with self.assertRaises(ValueError):
                    chrono.load_ring(bad_id, rings_dir=rings_dir)  # type: ignore[arg-type]
            with self.assertRaises(FileNotFoundError):
                chrono.load_ring(999, rings_dir=rings_dir)

    def test_prune_rings_keeps_active_ring_and_gc_only_unreferenced_blobs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx, spec, etc_root, rings_dir = _setup_chrono_env(Path(tmp))
            with mock.patch.object(portage, "load_profile_and_world", return_value=(None, set(), [])):
                for i in range(1, 6):
                    _seed_host_etc(ctx, spec, etc_root, {
                        "shared.conf": (b"shared-across-all\n", 0o644),
                        "unique.conf": (f"ring-{i}\n".encode(), 0o644),
                    })
                    chrono.record_ring(ctx, spec, rings_dir=rings_dir, etc_root=etc_root, note=f"r{i}")

            # Rewind to Ring #1 so active ring is the OLDEST ring!
            chrono.rewind_to_ring(ctx, 1, rings_dir=rings_dir, etc_root=etc_root)
            self.assertEqual(chrono.current_ring_id(rings_dir), 1)

            dry = chrono.prune_rings(rings_dir, keep=2, dry_run=True)
            self.assertEqual(dry["kept_rings"], [1, 5])
            self.assertEqual(dry["removed_rings"], [2, 3, 4])
            self.assertEqual(len(dry["removed_blobs"]), 3)
            self.assertEqual(len(chrono.list_rings(rings_dir)), 5)

            res = chrono.prune_rings(rings_dir, keep=2, dry_run=False)
            self.assertEqual(res["kept_rings"], [1, 5])
            self.assertEqual([r["id"] for r in chrono.list_rings(rings_dir)], [1, 5])
            # Shared blob + ring 1 unique + ring 5 unique = 3 blobs remain!
            remaining_blobs = [p.name for p in (rings_dir / "blobs").iterdir() if p.is_file()]
            self.assertEqual(len(remaining_blobs), 3)
            # Rewinding to Ring #5 still succeeds with all blobs intact
            chrono.rewind_to_ring(ctx, 5, rings_dir=rings_dir, etc_root=etc_root)
            self.assertEqual((etc_root / "unique.conf").read_bytes(), b"ring-5\n")

            for bad_keep in (0, -3, True):
                with self.assertRaises(ValueError):
                    chrono.prune_rings(rings_dir, keep=bad_keep)  # type: ignore[arg-type]


class TestStorageSnapshotHookAndCliHandlers(unittest.TestCase):
    def test_storage_snapshot_hook_modes_and_graceful_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx, spec, _, _ = _setup_chrono_env(Path(tmp))
            # Default none -> no calls
            with mock.patch.object(system, "run") as srun:
                self.assertIsNone(chrono.maybe_create_storage_snapshot(spec, 1))
                srun.assert_not_called()

            # snapper mode succeeds
            (spec.host_dir / "host.toml").write_text('[storage]\nbtrfs_snapshots = "snapper"\n', encoding="utf-8")
            with (
                mock.patch("shutil.which", side_effect=lambda b: "/usr/bin/snapper" if b == "snapper" else None),
                mock.patch.object(system, "run", return_value=subprocess.CompletedProcess(["snapper"], 0, "42\n", "")),
            ):
                self.assertEqual(chrono.maybe_create_storage_snapshot(spec, 1, note="test"), "snapper:42")

            # dry_run skips snapshot even when enabled
            with mock.patch.object(system, "run") as srun:
                self.assertIsNone(chrono.maybe_create_storage_snapshot(spec, 1, dry_run=True))
                srun.assert_not_called()

            # btrfs mode on non-Btrfs root warns gracefully and never crashes
            (spec.host_dir / "host.toml").write_text('[storage]\nbtrfs_snapshots = "btrfs"\n', encoding="utf-8")
            buf = io.StringIO()
            with (
                mock.patch("shutil.which", side_effect=lambda b: "/usr/bin/btrfs" if b == "btrfs" else None),
                mock.patch.object(system, "run", return_value=subprocess.CompletedProcess(["btrfs"], 1, "", "not a btrfs filesystem")),
                contextlib.redirect_stdout(buf),
            ):
                self.assertIsNone(chrono.maybe_create_storage_snapshot(spec, 2))
            self.assertIn("not a Btrfs subvolume", buf.getvalue())

            # btrfs mode on Btrfs root creates readonly snapshot
            calls: list[list[str]] = []
            def _fake_btrfs(cmd, **_kw):
                calls.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, "ok\n", "")
            with (
                mock.patch("shutil.which", side_effect=lambda b: "/usr/bin/btrfs" if b == "btrfs" else None),
                mock.patch.object(system, "run", side_effect=_fake_btrfs),
            ):
                snap = chrono.maybe_create_storage_snapshot(spec, 3)
            self.assertIsNotNone(snap)
            self.assertTrue(str(snap).startswith("/.snapshots/locezos-ring-0003-"))
            self.assertEqual(calls[0], ["btrfs", "subvolume", "show", "/"])
            self.assertEqual(calls[-1][:4], ["btrfs", "subvolume", "snapshot", "-r"])

            # auto mode with neither snapper nor btrfs returns None cleanly; OSError warns gracefully
            (spec.host_dir / "host.toml").write_text('[storage]\nbtrfs_snapshots = "auto"\n', encoding="utf-8")
            with mock.patch("shutil.which", return_value=None):
                self.assertIsNone(chrono.maybe_create_storage_snapshot(spec, 4))
            buf_err = io.StringIO()
            with (
                mock.patch("shutil.which", return_value="/usr/bin/snapper"),
                mock.patch.object(system, "run", side_effect=OSError("boom")),
                contextlib.redirect_stdout(buf_err),
            ):
                self.assertIsNone(chrono.maybe_create_storage_snapshot(spec, 4))
            self.assertIn("Storage snapshot skipped", buf_err.getvalue())

    def test_cmd_rings_list_diff_rollback_and_prune_cli_flows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx, spec, etc_root, rings_dir = _setup_chrono_env(Path(tmp))
            fake_layers = (layers.Layer("portage", lambda _ctx, _spec, *, dry_run, explicit=False: True),)

            # 1. Empty rings list hints 'bloom'
            buf0 = io.StringIO()
            with contextlib.redirect_stdout(buf0):
                chrono.cmd_rings(ctx, argparse.Namespace(rings_action="list", json=False, rings_dir=rings_dir))
            self.assertIn("bloom", buf0.getvalue())

            # 2. Record Rings #1, #2, #3 via cmd_bloom auto-Ring recording
            for idx, body in ((1, b"v1\n"), (2, b"v2\n"), (3, b"v3\n")):
                _seed_host_etc(ctx, spec, etc_root, {"demo.conf": (body, 0o644)})
                with (
                    mock.patch.object(layers, "LAYERS", fake_layers),
                    mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, set(), [])),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    packages.cmd_bloom(ctx, argparse.Namespace(host="mybox", target="all", dry_run=False, diff=False, no_ring=False, note=f"bloom-{idx}", weave=False, yes=False, rings_dir=rings_dir, etc_root=etc_root))
            self.assertEqual([r["id"] for r in chrono.list_rings(rings_dir)], [1, 2, 3])

            # 3. cmd_rings list / diff (explicit, default latest 2, single arg vs current) / prune (JSON + text)
            for action, extra in (("list", {}), ("diff", {"a": 1, "b": 2}), ("diff", {"a": None, "b": None}), ("diff", {"a": 1, "b": None}), ("prune", {"keep": 10, "dry_run": True})):
                jb = io.StringIO()
                with contextlib.redirect_stdout(jb):
                    chrono.cmd_rings(ctx, argparse.Namespace(rings_action=action, json=True, rings_dir=rings_dir, **extra))
                parsed = json.loads(jb.getvalue())
                self.assertIsInstance(parsed, dict)
                tb = io.StringIO()
                with contextlib.redirect_stdout(tb):
                    chrono.cmd_rings(ctx, argparse.Namespace(rings_action=action, json=False, rings_dir=rings_dir, **extra))
                self.assertTrue(tb.getvalue().strip())
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm_k:
                chrono.cmd_rings(ctx, argparse.Namespace(rings_action="prune", keep="bad", dry_run=True, json=False, rings_dir=rings_dir))
            self.assertEqual(cm_k.exception.code, 1)

            # 4. rings rollback dry-run preview (text + JSON) does not mutate disk
            r_dry = io.StringIO()
            with contextlib.redirect_stdout(r_dry):
                chrono.cmd_rings(ctx, argparse.Namespace(rings_action="rollback", target_id=1, dry_run=True, yes=False, json=False, rings_dir=rings_dir, etc_root=etc_root))
            self.assertIn("Rollback Preview", r_dry.getvalue())
            self.assertEqual((etc_root / "demo.conf").read_bytes(), b"v3\n")

            # 5. Roll back #3 -> #2 via rings_action="rollback" default target, then #2 -> #1 via explicit target_id
            rb = io.StringIO()
            with contextlib.redirect_stdout(rb):
                chrono.cmd_rings(ctx, argparse.Namespace(rings_action="rollback", target_id=None, dry_run=False, yes=True, json=True, rings_dir=rings_dir, etc_root=etc_root))
            rb_json = json.loads(rb.getvalue())
            self.assertEqual((rb_json["from_ring"], rb_json["to_ring"]), (3, 2))
            self.assertEqual((etc_root / "demo.conf").read_bytes(), b"v2\n")

            rb2 = io.StringIO()
            with contextlib.redirect_stdout(rb2):
                chrono.cmd_rollback(ctx, argparse.Namespace(target_id=1, dry_run=False, yes=True, json=True, rings_dir=rings_dir, etc_root=etc_root))
            rjson = json.loads(rb2.getvalue())
            self.assertEqual((rjson["from_ring"], rjson["to_ring"]), (2, 1))
            self.assertEqual((etc_root / "demo.conf").read_bytes(), b"v1\n")

            # 6. Rolling back again with default target when on Ring #1 fails cleanly (no earlier ring)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                chrono.cmd_rings(ctx, argparse.Namespace(rings_action="rollback", target_id=None, dry_run=False, yes=True, json=False, rings_dir=rings_dir, etc_root=etc_root))
            self.assertEqual(cm.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
