"""Unit tests for layers, Portage planning, /etc GC, hooks, doctor, fleet & deploy helpers."""

from __future__ import annotations

import argparse
import contextlib
import gzip
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from locezos import ai, cli, config, deploy, doctor, fleet, hardware, layers, mixins, packages, portage, realm, system, veil
from locezos.context import Context

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
from helpers import make_temp_repo


class TestDeployAndScripts(unittest.TestCase):
    def test_ssh_target_and_opts(self) -> None:
        self.assertEqual(deploy.ssh_target_user("root@oblivionis.locez.me"), "root")
        self.assertEqual(deploy.ssh_target_host("root@oblivionis.locez.me"), "oblivionis.locez.me")
        self.assertEqual(deploy.ssh_target_user("bare.example.com"), "root")

        base = deploy.ssh_opts(22)
        self.assertIn("BatchMode=yes", base)
        self.assertNotIn("-t", base)
        acc = deploy.ssh_opts(2222, accept_new=True)
        self.assertIn("StrictHostKeyChecking=accept-new", acc)
        eph = deploy.ssh_opts(22, accept_new=True, ephemeral=True)
        self.assertIn("StrictHostKeyChecking=no", eph)
        self.assertNotIn("StrictHostKeyChecking=accept-new", eph)
        tty = deploy.ssh_opts(22, tty=True)
        self.assertIn("-t", tty)
        self.assertNotIn("BatchMode=yes", tty)

    def test_all_posix_scripts_pass_sh_syntax_check(self) -> None:
        scripts = [
            *sorted(config.SCRIPTS_DIR.glob("*.sh")),
            config.REPO_ROOT / "hosts" / "common" / "etc" / "profile.d" / "60-locezos-env.sh",
        ]
        self.assertGreaterEqual(len(scripts), 6)
        for script in scripts:
            subprocess.run(["sh", "-n", str(script)], check=True)


class TestKernelAndLayers(unittest.TestCase):
    def test_kernel_states(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            host_dir = base / "host"
            linux_dir = base / "usr_src_linux"
            dotconfig = linux_dir / ".config"
            proc_gz = base / "config.gz"
            ctx = Context(base, base, kernel_link=linux_dir, kernel_dotconfig=dotconfig, proc_config_gz=proc_gz)
            spec = system.HostSpec("h", host_dir, base / "prof", ())

            self.assertEqual(layers.inspect_kernel(ctx, spec).state, "NONE")
            repo_cfg = host_dir / "kernel" / "config"
            repo_cfg.parent.mkdir(parents=True)
            repo_cfg.write_text("CONFIG_FOO=y\n", encoding="utf-8")
            self.assertEqual(layers.inspect_kernel(ctx, spec).state, "NO_LIVE")

            linux_dir.mkdir()
            self.assertEqual(layers.inspect_kernel(ctx, spec).state, "SEED")
            dotconfig.write_text("CONFIG_FOO=y\n", encoding="utf-8")
            self.assertEqual(layers.inspect_kernel(ctx, spec).state, "OK")
            dotconfig.write_text("CONFIG_FOO=n\n", encoding="utf-8")
            self.assertEqual(layers.inspect_kernel(ctx, spec).state, "DIFF")

            dotconfig.unlink()
            linux_dir.rmdir()
            with gzip.open(proc_gz, "wt", encoding="utf-8") as fh:
                fh.write("CONFIG_FOO=y\n")
            self.assertEqual(layers.inspect_kernel(ctx, spec).state, "OK")

    def test_four_layer_etc_and_service_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fw = make_temp_repo(base / "locezos")
            garden = make_temp_repo(base / "garden", repo_name="garden", with_mixins=False)
            (fw / "hosts" / "common" / "etc" / "a.conf").write_text("fw\n", encoding="utf-8")
            (fw / "hosts" / "common" / "etc" / "b.conf").write_text("fw\n", encoding="utf-8")
            (fw / "profiles" / "mixins" / "base" / "etc").mkdir(parents=True)
            (fw / "profiles" / "mixins" / "base" / "etc" / "a.conf").write_text("mixin\n", encoding="utf-8")
            (garden / "hosts" / "common" / "etc" / "b.conf").write_text("garden\n", encoding="utf-8")

            (garden / "profiles" / "hosts" / "h").mkdir(parents=True)
            (garden / "profiles" / "hosts" / "h" / "parent").write_text("locezos:mixins/base\nlocezos:mixins/hardening\n", encoding="utf-8")
            (garden / "hosts" / "h" / "etc").mkdir(parents=True)
            (garden / "hosts" / "h" / "etc" / "b.conf").write_text("host\n", encoding="utf-8")
            (garden / "hosts" / "h" / "services").write_text("sshd.service\n-fail2ban.service\n", encoding="utf-8")

            ctx = Context(fw, garden)
            spec = system.resolve_host(ctx, "h")
            etc_map = system.collect_etc_map(spec)
            self.assertEqual(etc_map[Path("a.conf")].read_text(), "mixin\n")
            self.assertEqual(etc_map[Path("b.conf")].read_text(), "host\n")
            self.assertIn(Path("ssh/sshd_config.d/90-locezos-hardening.conf"), etc_map)

            svcs = dict(system.collect_service_entries(spec, "services"))
            self.assertEqual(svcs["nftables-load.service"], False)
            self.assertEqual(svcs["fail2ban.service"], True)
            self.assertEqual(svcs["sshd.service"], False)

    def test_detect_cpu_flags_strips_atom_prefix(self) -> None:
        cp = mock.Mock(stdout="*/* CPU_FLAGS_X86: aes avx avx2\n")
        with mock.patch("shutil.which", return_value="/usr/bin/cpuid2cpuflags"), mock.patch.object(system, "run", return_value=cp):
            self.assertEqual(system.detect_cpu_flags(True), 'CPU_FLAGS_X86="aes avx avx2"')
        cp_plain = mock.Mock(stdout="CPU_FLAGS_ARM: neon sha1\n")
        with mock.patch("shutil.which", return_value="/usr/bin/cpuid2cpuflags"), mock.patch.object(system, "run", return_value=cp_plain):
            self.assertEqual(system.detect_cpu_flags(True), 'CPU_FLAGS_ARM="neon sha1"')

    def test_plan_etc_hooks_ordering_and_validation_guard(self) -> None:
        hooks = layers.plan_etc_hooks([
            Path("nftables.conf"),
            Path("sysctl.d/90-locezos-tuning.conf"),
            Path("systemd/system/nftables-load.service.d/10-etc-conf.conf"),
            Path("ssh/sshd_config.d/90-locezos-hardening.conf"),
            Path("fail2ban/jail.d/10-sshd.local"),
            Path("udev/rules.d/99-test.rules"),
            Path("locale.gen"),
            Path("systemd/journald.conf.d/90-locezos.conf"),
            Path("fonts/local.conf"),
            Path("motd"),
        ])
        self.assertEqual(
            [h.name for h in hooks],
            ["systemd-reload", "sysctl", "udev", "locale-gen", "sshd", "nftables", "fail2ban", "journald", "fontconfig"],
        )

        sshd_hook = next(h for h in hooks if h.name == "sshd")
        calls: list[list[str]] = []
        buf = io.StringIO()
        with (
            mock.patch("shutil.which", return_value="/usr/sbin/sshd"),
            mock.patch.object(layers, "batch_systemd_query", return_value={"sshd.service": ("enabled", True, False)}),
            mock.patch.object(system, "run", side_effect=lambda cmd, **_kw: calls.append(cmd) or mock.Mock(returncode=1, stdout="", stderr="bad sshd_config")),
            contextlib.redirect_stdout(buf),
        ):
            layers.run_etc_hooks([sshd_hook])
        self.assertEqual(calls, [["sshd", "-t"]])
        self.assertIn("Validation failed", buf.getvalue())

    def test_parse_systemctl_show_batch_and_zero_fork_plan_dir_sync(self) -> None:
        sample = (
            "LoadState=loaded\nActiveState=active\nUnitFileState=enabled\n\n"
            "LoadState=loaded\nActiveState=failed\nUnitFileState=enabled\n\n"
            "LoadState=not-found\nActiveState=inactive\nUnitFileState=\n"
        )
        parsed = layers._parse_systemctl_show(sample, ["sshd.service", "fail2ban.service", "missing.service"])
        self.assertEqual(parsed["sshd.service"], ("enabled", True, False))
        self.assertEqual(parsed["fail2ban.service"], ("enabled", False, True))
        self.assertEqual(parsed["missing.service"], ("not-found", False, False))

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_hi, src_lo, dst = base / "hi", base / "lo", base / "dst"
            for d in (src_hi, src_lo, dst):
                d.mkdir()
            (src_hi / "a.conf").write_text("hi\n", encoding="utf-8")
            (src_lo / "a.conf").write_text("lo\n", encoding="utf-8")
            (src_lo / "b.conf").write_text("same\n", encoding="utf-8")
            (src_lo / "etc").mkdir()
            (src_lo / "etc" / "ignored.conf").write_text("x\n", encoding="utf-8")
            (dst / "a.conf").write_text("old\n", encoding="utf-8")
            (dst / "b.conf").write_text("same\n", encoding="utf-8")
            (dst / "stale.conf").write_text("bye\n", encoding="utf-8")
            (dst / "cross-aarch64").write_text("keep\n", encoding="utf-8")

            changes = portage._plan_dir_sync("repos", [src_hi, src_lo], dst, excludes=("etc/", "cross-*"))
            self.assertEqual(changes, ["repos: [DELETE] stale.conf", "repos: [UPDATE] a.conf"])

    def test_etc_ownership_manifest_prunes_orphans_and_preserves_hand_edited(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = make_temp_repo(base / "locezos")
            etc_root = base / "etc"
            manifest = base / "managed-etc.json"
            etc_root.mkdir()
            (etc_root / "fstab").write_text("# unmanaged\n", encoding="utf-8")

            prof = repo / "profiles" / "hosts" / "box"
            host = repo / "hosts" / "box"
            prof.mkdir(parents=True)
            host.mkdir(parents=True)
            (prof / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\n../../mixins/hardening\n", encoding="utf-8")

            ctx = Context(repo, repo, etc_manifest_path=manifest)
            spec = system.resolve_host(ctx, "box")

            etc_map = system.collect_etc_map(spec)
            hashes: dict[str, str] = {}
            for rel, src in etc_map.items():
                data = system.read_etc_content(ctx, spec, src)
                dst = etc_root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
                dst.chmod(system.desired_mode(src))
                hashes[rel.as_posix()] = layers._sha256_bytes(data)
            layers.save_etc_manifest(manifest, hashes, sudo=False)
            self.assertEqual(layers.plan_etc(ctx, spec, etc_root=etc_root), [])

            (etc_root / "nftables.conf").write_text("# hand edited\n", encoding="utf-8")
            (prof / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\n", encoding="utf-8")
            diffs = {
                ch.dst.relative_to(etc_root).as_posix(): ch.action
                for ch in layers.plan_etc(ctx, system.resolve_host(ctx, "box"), etc_root=etc_root)
            }
            self.assertEqual(diffs.get("fail2ban/jail.d/10-sshd.local"), "PRUNE")
            self.assertEqual(diffs.get("ssh/sshd_config.d/90-locezos-hardening.conf"), "PRUNE")
            self.assertEqual(diffs.get("nftables.conf"), "KEEP_MODIFIED")
            self.assertNotIn("fstab", diffs)


class TestDoctorFleetAndServices(unittest.TestCase):
    def test_doctor_checks_cfg_protect_binpkg_gpg_and_git_parser(self) -> None:
        self.assertEqual(
            doctor._parse_git_porcelain_v2("# branch.oid abc\n# branch.ab +2 -3\n1 .M N... foo\n? untracked\n"),
            (2, 2, 3),
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = make_temp_repo(base / "locezos")
            etc_dir = base / "etc"
            portage_dir = etc_dir / "portage"
            portage_dir.mkdir(parents=True)
            (etc_dir / "._cfg0000_fstab").write_text("# pending\n", encoding="utf-8")

            host_dir = repo / "hosts" / "box"
            prof_dir = repo / "profiles" / "hosts" / "box"
            (host_dir / "binrepos.conf").mkdir(parents=True)
            prof_dir.mkdir(parents=True)
            (prof_dir / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\n../../mixins/base\n", encoding="utf-8")

            ctx = Context(repo, repo, portage_dst=portage_dir)
            spec = system.resolve_host(ctx, "box")
            with (
                mock.patch.object(portage, "preserved_rebuild_atoms", return_value=["app-misc/broken"]),
                mock.patch("shutil.which", return_value=None),
            ):
                checks = {c.name: c for c in doctor.run_doctor_checks(ctx, spec, etc_root=etc_dir)}
            self.assertEqual(checks["config-protect"].status, "warn")
            self.assertEqual(checks["binpkg-gpg"].status, "fail")
            self.assertEqual(checks["preserved-rebuild"].status, "warn")
            self.assertEqual(checks["profile-lint"].status, "ok")

    def test_fleet_status_doctor_and_json_card_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fw = make_temp_repo(base / "locezos")
            garden = make_temp_repo(base / "my-blooms", repo_name="my-blooms", with_mixins=False)
            for h in ("alpha", "beta"):
                (garden / "hosts" / h).mkdir(parents=True)
                (garden / "profiles" / "hosts" / h).mkdir(parents=True)
                (garden / "profiles" / "hosts" / h / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\nlocezos:mixins/base\n", encoding="utf-8")
            (garden / "garden.toml").write_text(
                '[hosts.alpha]\nlocal = true\n\n[hosts.beta]\nssh = "root@beta.example.com"\nport = 2222\nalias = "myos"\n',
                encoding="utf-8",
            )

            ctx = Context(fw, garden, portage_dst=base / "etc_portage")
            hosts = {h.name: h for h in fleet.load_fleet_hosts(ctx)}
            self.assertTrue(hosts["alpha"].local)
            self.assertEqual((hosts["beta"].ssh, hosts["beta"].port, hosts["beta"].alias), ("root@beta.example.com", 2222, "myos"))

            parser = cli.build_parser()
            buf = io.StringIO()
            with (
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, set(), [])),
                contextlib.redirect_stdout(buf),
            ):
                layers.cmd_card(ctx, parser.parse_args(["--host", "alpha", "card", "--json"]))
            self.assertEqual(json.loads(buf.getvalue())["host"], "alpha")

            buf2 = io.StringIO()
            with (
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, set(), [])),
                contextlib.redirect_stdout(buf2),
            ):
                layers.cmd_status(ctx, parser.parse_args(["--host", "alpha", "status", "--json"]))
            self.assertIn("portage_changes", json.loads(buf2.getvalue()))

            # garden doctor --hosts alpha --json runs locally cleanly
            buf3 = io.StringIO()
            with (
                mock.patch.object(doctor, "run_doctor_checks", return_value=[doctor.DoctorCheck("profile-lint", "ok", "clean")]),
                contextlib.redirect_stdout(buf3),
            ):
                fleet.cmd_garden(ctx, parser.parse_args(["garden", "doctor", "--hosts", "alpha", "--json"]))
            doc_data = json.loads(buf3.getvalue())
            self.assertTrue(doc_data["ok"])
            self.assertEqual(doc_data["hosts"][0]["host"], "alpha")

            # AI-native `status context --json`, `status probe --json`, `doctor lint --strict`, and `doctor verify --json`
            cbuf = io.StringIO()
            with (
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, set(), [])),
                contextlib.redirect_stdout(cbuf),
            ):
                ai.cmd_context(ctx, cli.parse_cli_args(parser, ["--host", "alpha", "status", "context", "--json", "--no-doctor", "--no-probe"]))
            csnap = json.loads(cbuf.getvalue())
            self.assertEqual(csnap["host"], "alpha")
            self.assertIn("placement_rules", csnap)
            self.assertIn("available_mixins", csnap)

            pbuf = io.StringIO()
            with contextlib.redirect_stdout(pbuf):
                hardware.cmd_probe(ctx, cli.parse_cli_args(parser, ["status", "probe", "--json"]))
            self.assertIn("arch", json.loads(pbuf.getvalue()))

            with contextlib.redirect_stdout(io.StringIO()):
                mixins.cmd_lint(ctx, cli.parse_cli_args(parser, ["doctor", "lint", "--strict"]))

            vbuf = io.StringIO()
            with contextlib.redirect_stdout(vbuf):
                ai.cmd_verify(ctx, cli.parse_cli_args(parser, ["--host", "alpha", "doctor", "verify", "--json"]))
            vrep = json.loads(vbuf.getvalue())
            self.assertTrue(vrep["ok"])
            self.assertTrue(vrep["lint"]["ok"])

            # Introduce invalid host.toml key -> doctor verify --json must fail cleanly with exit 1
            (garden / "hosts" / "alpha" / "host.toml").write_text("[network]\nbad_field = 1\n", encoding="utf-8")
            vbuf2 = io.StringIO()
            with contextlib.redirect_stdout(vbuf2), self.assertRaises(SystemExit) as cm:
                ai.cmd_verify(ctx, cli.parse_cli_args(parser, ["--host", "alpha", "doctor", "verify", "--json"]))
            self.assertEqual(cm.exception.code, 1)
            vrep2 = json.loads(vbuf2.getvalue())
            self.assertFalse(vrep2["ok"])
            self.assertGreaterEqual(vrep2["lint"]["errors"], 1)

            # garden update: --local calls cmd_update directly; multi-host fleet fans out with `garden update --local`
            with mock.patch.object(fleet, "cmd_update") as m_upd:
                fleet.cmd_garden(ctx, cli.parse_cli_args(parser, ["--host", "alpha", "garden", "update", "--local", "--no-bloom", "--dry-run"]))
            m_upd.assert_called_once()
            seen_ssh: list[list[str]] = []
            with mock.patch.object(system, "run", side_effect=lambda cmd, **_kw: seen_ssh.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, "", "")):
                fleet._run_fleet_action(ctx, hosts["beta"], "update", dry_run=True, no_bloom=True)
            self.assertIn("garden update --local --no-bloom --dry-run", seen_ssh[0][-1])

    def test_services_layer_batches_systemctl_and_weave_autounmask_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = make_temp_repo(base / "locezos")
            host_dir = repo / "hosts" / "box"
            prof_dir = repo / "profiles" / "hosts" / "box"
            host_dir.mkdir(parents=True)
            prof_dir.mkdir(parents=True)
            (prof_dir / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\n../../mixins/base\n", encoding="utf-8")
            (host_dir / "services").write_text("a.service\nb.service\n-c.service\n", encoding="utf-8")

            portage_dst = base / "etc_portage"
            (portage_dst / "package.accept_keywords").mkdir(parents=True)
            (portage_dst / "package.accept_keywords" / "._cfg0000_zz-autounmask").write_text("app-misc/x ~amd64\n", encoding="utf-8")

            ctx = Context(repo, repo, portage_dst=portage_dst)
            spec = system.resolve_host(ctx, "box")

            calls: list[list[str]] = []
            buf = io.StringIO()
            with (
                mock.patch.object(
                    layers,
                    "batch_systemd_query",
                    return_value={
                        "a.service": ("disabled", False, False),
                        "b.service": ("disabled", False, False),
                        "c.service": ("enabled", True, False),
                    },
                ),
                mock.patch.object(system, "run", side_effect=lambda cmd, **kw: calls.append(cmd)),
                contextlib.redirect_stdout(buf),
            ):
                layers.LAYER_MAP["services"].reconcile(ctx, spec, dry_run=False)
            self.assertIn(["systemctl", "disable", "--now", "--", "c.service"], calls)
            self.assertIn(["systemctl", "enable", "--", "a.service", "b.service"], calls)

            wbuf = io.StringIO()
            with (
                mock.patch.object(portage, "apply_portage", return_value=False),
                mock.patch.object(system, "run", return_value=subprocess.CompletedProcess(["emerge"], 1, "", "")),
                contextlib.redirect_stdout(wbuf),
                self.assertRaises(subprocess.CalledProcessError),
            ):
                packages.run_weave(ctx, spec, scope="profile", dry_run=False)
            self.assertIn("sudo dispatch-conf", wbuf.getvalue())

    def test_bloom_dry_run_diff_garden_clone_link_and_doctor_strict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fw = make_temp_repo(base / "locezos")
            garden = make_temp_repo(base / "my-blooms", repo_name="my-blooms", with_mixins=False)
            (garden / "hosts" / "box" / "etc").mkdir(parents=True)
            (garden / "profiles" / "hosts" / "box").mkdir(parents=True)
            (garden / "profiles" / "hosts" / "box" / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\nlocezos:mixins/base\n", encoding="utf-8")
            src = garden / "hosts" / "box" / "etc" / "demo.conf"
            src.write_text("key=new\n", encoding="utf-8")
            live = base / "etc" / "demo.conf"
            live.parent.mkdir(parents=True)
            live.write_text("key=old\n", encoding="utf-8")

            ctx = Context(fw, garden, etc_manifest_path=base / "managed-etc.json", portage_dst=base / "etc_portage")
            parser = cli.build_parser()
            ch = layers.EtcChange("UPDATE", live, src, 0o644, b"key=new\n")
            buf = io.StringIO()
            with mock.patch.object(layers, "plan_etc", return_value=[ch]), contextlib.redirect_stdout(buf):
                packages.cmd_bloom(ctx, parser.parse_args(["--host", "box", "bloom", "etc", "--dry-run", "--diff"]))
            out = buf.getvalue()
            self.assertIn("Inline unified diff", out)
            self.assertIn("-key=old", out)
            self.assertIn("+key=new", out)

            # garden link & clone bind GARDEN_CONFIG_PATHS[0]
            link_cfg = base / "cfg" / "garden"
            cloned = base / "cloned-blooms"
            with mock.patch.object(config, "GARDEN_CONFIG_PATHS", (link_cfg,)), contextlib.redirect_stdout(io.StringIO()):
                fleet.cmd_garden(ctx, parser.parse_args(["garden", "link", str(garden)]))
                self.assertEqual(link_cfg.read_text(encoding="utf-8").strip(), str(garden.resolve()))

                def _fake_clone(cmd, **_kw):
                    make_temp_repo(Path(cmd[-1]), repo_name="cloned-blooms", with_mixins=False)
                    return mock.Mock(returncode=0)

                with mock.patch.object(system, "run", side_effect=_fake_clone):
                    fleet.cmd_garden(ctx, parser.parse_args(["garden", "clone", "https://example.com/cloned.git", str(cloned)]))
                self.assertEqual(link_cfg.read_text(encoding="utf-8").strip(), str(cloned.resolve()))

                seen_dest: list[str] = []
                def _fake_clone_dot(cmd, **_kw):
                    seen_dest.append(cmd[-1])
                    make_temp_repo(Path(cmd[-1]), repo_name="my-blooms", with_mixins=False)
                    return mock.Mock(returncode=0)
                with mock.patch.object(system, "run", side_effect=_fake_clone_dot), mock.patch.object(Path, "home", return_value=base / "h"):
                    (base / "h").mkdir()
                    fleet.cmd_garden(ctx, parser.parse_args(["garden", "clone", "/tmp/src/my.blooms", "--no-link"]))
                self.assertEqual(Path(seen_dest[0]).name, "my.blooms")

            # Invalid garden.toml port (string / bool) fails cleanly via ui.die (no raw ValueError)
            for bad_port in ('"abc"', "true"):
                (garden / "garden.toml").write_text(f"[hosts.box]\nport = {bad_port}\n", encoding="utf-8")
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                    fleet.load_fleet_hosts(ctx)
                self.assertEqual(cm.exception.code, 1)

            # doctor --strict exits 1 on warn even when fix=None (text & json)
            warn_only = [doctor.DoctorCheck("git:garden", "warn", "status failed", None)]
            for extra in ([], ["--json"]):
                with mock.patch.object(doctor, "run_doctor_checks", return_value=warn_only), contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm:
                    doctor.cmd_doctor(ctx, parser.parse_args(["--host", "box", "doctor", "--strict", *extra]))
                self.assertEqual(cm.exception.code, 1)

    def test_realm_and_veil_layers_bloom_and_verify(self) -> None:
        self.assertIn("realm", layers.LAYER_MAP)
        self.assertIn("veil", layers.LAYER_MAP)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fw = make_temp_repo(base / "locezos")
            garden = make_temp_repo(base / "my-blooms", repo_name="my-blooms", with_mixins=False)
            (garden / "hosts" / "plain").mkdir(parents=True)
            (garden / "profiles" / "hosts" / "plain").mkdir(parents=True)
            (garden / "profiles" / "hosts" / "plain" / "parent").write_text(
                "gentoo:default/linux/amd64/23.0/systemd\nlocezos:mixins/base\n", encoding="utf-8"
            )
            ctx = Context(fw, garden, etc_manifest_path=base / "managed-etc.json", portage_dst=base / "etc_portage")
            spec = system.resolve_host(ctx, "plain")

            # Host without [system]/[users]/[storage] or secrets/*.age: zero noise, zero /etc or /run touches!
            buf = io.StringIO()
            with (
                mock.patch.object(veil, "DEFAULT_OUT_DIR", base / "run_secrets"),
                mock.patch.object(realm, "reconcile_realm") as m_realm,
                mock.patch.object(veil, "reveal_secrets") as m_veil,
                contextlib.redirect_stdout(buf),
            ):
                self.assertFalse(layers.LAYER_MAP["realm"].reconcile(ctx, spec, dry_run=False, explicit=False))
                self.assertFalse(layers.LAYER_MAP["veil"].reconcile(ctx, spec, dry_run=False, explicit=False))
            m_realm.assert_not_called()
            m_veil.assert_not_called()
            self.assertEqual(buf.getvalue(), "")

            # Host with realm + storage + veil secrets: layers delegate, services include fstrim.timer, bloom & verify pass
            (garden / "hosts" / "plain" / "host.toml").write_text(
                '[system]\nhostname = "plain"\ntimezone = "UTC"\n\n[storage]\ntrim = true\n', encoding="utf-8"
            )
            sdir = garden / "hosts" / "plain" / "secrets"
            sdir.mkdir()
            (sdir / "db_pass.age").write_bytes(b"-----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n-----END AGE ENCRYPTED FILE-----\n")

            with mock.patch.object(layers, "batch_systemd_query", return_value={"fstrim.timer": ("disabled", False, False)}) as bsq:
                svcs = layers.inspect_services(spec, ctx=ctx)
                self.assertIn("fstrim.timer", [r.unit for r in svcs])
                bsq.assert_called_once()

            parser = cli.build_parser()
            with (
                mock.patch.object(veil, "DEFAULT_OUT_DIR", base / "run_secrets"),
                mock.patch.object(realm, "reconcile_realm", return_value=True) as m_realm,
                mock.patch.object(veil, "reveal_secrets", return_value=True) as m_veil,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                packages.cmd_bloom(ctx, parser.parse_args(["--host", "plain", "bloom", "realm"]))
                packages.cmd_bloom(ctx, parser.parse_args(["--host", "plain", "bloom", "veil"]))
            m_realm.assert_called_once_with(ctx, spec, dry_run=False, explicit=True)
            m_veil.assert_called_once_with(ctx, spec, dry_run=False, explicit=True)

            # bloom (all) reconciles realm & veil layers cleanly, and doctor verify validates both
            with (
                mock.patch.object(veil, "DEFAULT_OUT_DIR", base / "run_secrets"),
                mock.patch.object(portage, "apply_portage", return_value=False),
                mock.patch.object(layers, "plan_etc", return_value=[]),
                mock.patch.object(layers, "save_etc_manifest"),
                mock.patch.object(layers, "inspect_services", return_value=[]),
                mock.patch.object(layers, "inspect_eselect", return_value=[]),
                mock.patch.object(realm, "reconcile_realm", return_value=True) as m_realm_all,
                mock.patch.object(veil, "reveal_secrets", return_value=True) as m_veil_all,
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, set(), [])),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                packages.cmd_bloom(ctx, argparse.Namespace(host="plain", target="all", dry_run=False, diff=False, weave=False, yes=False))
            m_realm_all.assert_called_once_with(ctx, spec, dry_run=False, explicit=False)
            m_veil_all.assert_called_once_with(ctx, spec, dry_run=False, explicit=False)

            vrep = ai.run_verify(ctx, spec, strict_lint=True)
            self.assertTrue(vrep["ok"])
            self.assertTrue(vrep["lint"]["ok"])  # type: ignore[index]

    def test_pure_unified_host_eselect_card_status_diff_bloom_and_ai(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fw = make_temp_repo(base / "locezos")
            (fw / "profiles" / "mixins" / "tools" / "packages").write_text("app-misc/mc\nnet-misc/telnet-bsd\n", encoding="utf-8")
            garden = make_temp_repo(base / "my-blooms", repo_name="my-blooms", with_mixins=False)
            hdir = garden / "hosts" / "unibox"
            (hdir / "files").mkdir(parents=True)
            script = hdir / "files" / "uni-hook.sh"
            script.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
            script.chmod(0o755)
            (hdir / "host.toml").write_text(
                '[host]\narch = "arm64"\nmixins = ["binpkg", "base", "tools", "hardening"]\n\n'
                '[hardware]\nmake_jobs = 4\nemerge_jobs = 2\nbinhost = "ustc"\n\n'
                '[portage]\npackages = ["app-editors/neovim"]\nexclude = ["net-misc/telnet-bsd"]\n'
                '[portage.overlays]\nguru = "https://github.com/gentoo-mirror/guru.git"\n'
                '[portage.use]\n"media-video/mpv" = ["vaapi", "-dvd"]\n\n'
                '[services]\nenable = ["sshd"]\ndisable = ["fstrim.timer"]\n'
                '[services.eselect]\npinentry = "pinentry-qt6"\n\n'
                '[storage]\ntrim = true\n\n'
                '[network]\nssh_port = 2222\nopen_tcp_ports = [443]\n\n'
                '[etc."sysctl.d/99-uni.conf"]\ncontent = "vm.swappiness = 10\\n"\nmode = "0644"\n\n'
                '[etc."uni-hook.sh"]\nsource = "files/uni-hook.sh"\n',
                encoding="utf-8",
            )
            self.assertFalse((garden / "profiles" / "hosts" / "unibox").exists())
            ctx = Context(fw, garden, portage_dst=base / "etc_portage", etc_manifest_path=base / "managed-etc.json")
            spec = system.resolve_host(ctx, "unibox")
            parser = cli.build_parser()

            # inspect_eselect merges [services.eselect] and preserves classic hosts/<h>/eselect entries
            with mock.patch.object(system, "run", return_value=mock.Mock(returncode=0, stdout="pinentry-curses\n")):
                es = layers.inspect_eselect(spec)
            self.assertEqual([(r.module, r.target, r.is_ok) for r in es], [("pinentry", "pinentry-qt6", False)])
            (hdir / "eselect").write_text("editor /usr/bin/vim\npinentry pinentry-tty\n", encoding="utf-8")
            with mock.patch.object(system, "run", return_value=mock.Mock(returncode=0, stdout="/usr/bin/vim\n")):
                es2 = layers.inspect_eselect(spec)
            self.assertEqual([(r.module, r.target) for r in es2], [("editor", "/usr/bin/vim"), ("pinentry", "pinentry-qt6")])
            (hdir / "eselect").unlink()

            # [services].disable overrides [storage].trim = true cleanly
            svc_entries = dict(layers._service_entries(spec, False))
            self.assertTrue(svc_entries["fstrim.timer"])
            self.assertFalse(svc_entries["sshd.service"])

            # card, status, diff & bloom --dry-run --diff work seamlessly with zero profiles/hosts/<h>/
            fake_es = [layers.EselectStatus("pinentry", "pinentry-qt6", "pinentry-qt6", True)]
            with (
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-editors/neovim"}, set(), [])),
                mock.patch.object(layers, "_spawn_host_probes", return_value=([], [])),
                mock.patch.object(layers, "_drain_host_probes", return_value=([], fake_es)),
            ):
                cbuf = io.StringIO()
                with contextlib.redirect_stdout(cbuf):
                    layers.cmd_card(ctx, parser.parse_args(["--host", "unibox", "card", "--json"]))
                cdata = json.loads(cbuf.getvalue())
                self.assertEqual(cdata["host"], "unibox")
                self.assertEqual(cdata["mixins"], ["binpkg", "base", "tools", "hardening"])
                self.assertEqual(cdata["eselect"], {"pinentry": "pinentry-qt6"})

                sbuf = io.StringIO()
                with contextlib.redirect_stdout(sbuf):
                    layers.cmd_status(ctx, parser.parse_args(["--host", "unibox", "status", "--json"]))
                sdata = json.loads(sbuf.getvalue())
                self.assertTrue(sdata["portage_changes"])
                etc_srcs = {c["src"] for c in sdata["etc_changes"]}
                self.assertIn("hosts/unibox/host.toml", etc_srcs)
                self.assertIn("hosts/unibox/files/uni-hook.sh", etc_srcs)

                # AI context snapshot & verify work cleanly on pure unified host
                snap = ai.collect_context_snapshot(ctx, spec, include_doctor=False, probe_local=False)
                self.assertEqual(snap["arch"], "arm64")
                self.assertEqual(snap["packages"]["host_added"], ["app-editors/neovim"])  # type: ignore[index]
                self.assertEqual(snap["packages"]["host_excluded"], ["net-misc/telnet-bsd"])  # type: ignore[index]
                self.assertEqual(snap["host_use_rules"], {"media-video/mpv": ["vaapi", "-dvd"]})
                self.assertIn("guru", snap["overlays"])  # type: ignore[operator]
                for kw in ("[host]", "[etc", "content", "source"):
                    self.assertIn(kw, ai.PLACEMENT_CONSTRAINTS["host_toml"])

                vrep = ai.run_verify(ctx, spec, strict_lint=True)
                self.assertTrue(vrep["ok"], f"verify failed: {vrep}")
                self.assertTrue(vrep["lint"]["ok"])  # type: ignore[index]

            # Internal cmd_diff helper & `bloom portage --dry-run --diff` show compiled portage diff
            dbuf = io.StringIO()
            with contextlib.redirect_stdout(dbuf):
                layers.cmd_diff(ctx, argparse.Namespace(host="unibox", scope="portage"))
            self.assertIn("MAKEOPTS=\"-j4 -l4\"", dbuf.getvalue())
            self.assertIn("mirrors.ustc.edu.cn", dbuf.getvalue())

            bbuf = io.StringIO()
            with (
                mock.patch.object(layers, "inspect_services", return_value=[]),
                mock.patch.object(layers, "inspect_eselect", return_value=fake_es),
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-editors/neovim"}, set(), [])),
                contextlib.redirect_stdout(bbuf),
            ):
                packages.cmd_bloom(ctx, parser.parse_args(["--host", "unibox", "bloom", "portage", "--dry-run", "--diff"]))
            self.assertIn("Inline unified diff", bbuf.getvalue())
            self.assertIn("MAKEOPTS=\"-j4 -l4\"", bbuf.getvalue())


if __name__ == "__main__":
    unittest.main()
