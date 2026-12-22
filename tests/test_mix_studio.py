"""Unit tests for `locezos mix`, `mix_ops`, transactional `HostDraft` & TUI modal helpers."""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from locezos import cli, draft as draft_lib, grimoire, mix, mix_ops, mix_tui, mixins, portage, realm, system

from helpers import make_host_ctx, make_temp_repo


class TestMixAndStudio(unittest.TestCase):
    def _run_mix(self, ctx, host: str, argv: list[str]) -> str:
        parser = cli.build_parser()
        args = cli.parse_cli_args(parser, ["--host", host, "mix", *argv])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            mix.cmd_mix(ctx, args)
        return buf.getvalue()

    def test_mix_add_rm_mixin_and_arch_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "armbox", arch="arm64", split=True)
            self._run_mix(ctx, "armbox", ["add", "dev"])
            parent = (ctx.garden_root / "profiles" / "hosts" / "armbox" / "parent").read_text(encoding="utf-8")
            self.assertIn("locezos:mixins/dev", parent)
            self.assertIn("already active", self._run_mix(ctx, "armbox", ["add", "dev"]))

            with self.assertRaises(SystemExit) as err:
                self._run_mix(ctx, "armbox", ["add", "gaming"])
            self.assertEqual(err.exception.code, 1)

            self._run_mix(ctx, "armbox", ["rm", "dev"])
            self.assertNotIn("locezos:mixins/dev", (ctx.garden_root / "profiles" / "hosts" / "armbox" / "parent").read_text(encoding="utf-8"))

    def test_mix_packages_exclusions_and_single_overlay_keyword(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "mybox", arch="amd64")
            pkgs_path = ctx.garden_root / "profiles" / "hosts" / "mybox" / "packages"
            ov_kw_path = ctx.garden_root / "hosts" / "mybox" / "package.accept_keywords" / "00-overlays"

            self.assertIn("already inherited", self._run_mix(ctx, "mybox", ["add", "app-misc/mc"]))
            self._run_mix(ctx, "mybox", ["add", "app-misc/fastfetch", "app-misc/coolpkg::guru"])
            self._run_mix(ctx, "mybox", ["rm", "net-misc/telnet-bsd"])

            pkgs_text = pkgs_path.read_text(encoding="utf-8")
            self.assertIn("app-misc/fastfetch", pkgs_text)
            self.assertIn("app-misc/coolpkg", pkgs_text)
            self.assertIn("-net-misc/telnet-bsd", pkgs_text)
            self.assertIn("app-misc/coolpkg::guru ~amd64", ov_kw_path.read_text(encoding="utf-8"))
            self.assertNotIn("*/*::guru", ov_kw_path.read_text(encoding="utf-8"))
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

            self._run_mix(ctx, "mybox", ["add", "net-misc/telnet-bsd"])
            self.assertNotIn("net-misc/telnet-bsd", pkgs_path.read_text(encoding="utf-8"))
            self._run_mix(ctx, "mybox", ["rm", "app-misc/coolpkg"])
            self.assertFalse(ov_kw_path.exists())
            self.assertIn("tools", self._run_mix(ctx, "mybox", ["show"]))

    def test_mix_pick_short_name_and_exact_atom_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "mybox", arch="amd64")
            self._run_mix(ctx, "mybox", ["pick", "gaming", "gamescope", "librime"])

            prof = ctx.garden_root / "profiles" / "hosts" / "mybox"
            pkgs = (prof / "packages").read_text(encoding="utf-8")
            self.assertIn("gui-wm/gamescope", pkgs)
            self.assertIn("app-i18n/librime", pkgs)
            self.assertNotIn("librime-lua", pkgs)
            self.assertIn("gui-wm/gamescope pipewire", (prof / "package.use").read_text(encoding="utf-8"))
            pkw = (prof / "package.accept_keywords").read_text(encoding="utf-8")
            self.assertIn(">=gui-wm/gamescope-3.17 ~amd64", pkw)
            self.assertNotIn("app-i18n/librime-lua", pkw)
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

    def test_mix_overlay_xml_lookup_add_and_rm(self) -> None:
        sample_xml = (
            "<repositories>"
            "<repo><name>guru</name>"
            '<source type="mercurial">https://hg.example.org/guru</source>'
            '<source type="git">https://github.com/gentoo-mirror/guru.git</source>'
            "</repo>"
            "</repositories>"
        )
        self.assertEqual(mix_ops.parse_overlay_xml(sample_xml, "guru"), ("git", "https://github.com/gentoo-mirror/guru.git"))
        self.assertIsNone(mix_ops.parse_overlay_xml(sample_xml, "missing"))

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "repositories.xml"
            cache.write_text(sample_xml, encoding="utf-8")
            self.assertEqual(mix_ops.lookup_gentoo_overlay("guru", cache_path=cache), ("git", "https://github.com/gentoo-mirror/guru.git"))

            ctx = make_host_ctx(base, "mybox", arch="amd64")
            with mock.patch.object(mix_ops, "lookup_gentoo_overlay", return_value=("git", "https://github.com/gentoo-mirror/guru.git")):
                self._run_mix(ctx, "mybox", ["overlay", "add", "guru"])
            self.assertTrue((ctx.garden_root / "hosts" / "mybox" / "repos.conf" / "guru.conf").is_file())

            self._run_mix(ctx, "mybox", ["overlay", "add", "custom", "https://example.com/custom.git", "--all-keywords"])
            self._run_mix(ctx, "mybox", ["add", "app-misc/bar::custom2"])
            self._run_mix(ctx, "mybox", ["overlay", "rm", "custom"])
            kw_after = (ctx.garden_root / "hosts" / "mybox" / "package.accept_keywords" / "00-overlays").read_text(encoding="utf-8")
            self.assertNotIn("::custom ~amd64", kw_after)
            self.assertIn("app-misc/bar::custom2 ~amd64", kw_after)

    def test_mix_use_service_adopt_inspect_and_search(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "mybox", arch="amd64")
            self._run_mix(ctx, "mybox", ["use", "media-video/mpv", "vaapi", "dvd"])
            self._run_mix(ctx, "mybox", ["use", "media-video/mpv", "-dvd", "pipewire"])
            puse = ctx.garden_root / "profiles" / "hosts" / "mybox" / "package.use"
            self.assertIn("media-video/mpv -dvd pipewire vaapi", puse.read_text(encoding="utf-8"))
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

            for bad_argv in (["use", "*/*", "foo"], ["use", "media-video/mpv", "VIDEO_CARDS:"]):
                with self.assertRaises(SystemExit) as err:
                    self._run_mix(ctx, "mybox", bad_argv)
                self.assertEqual(err.exception.code, 1)

            self._run_mix(ctx, "mybox", ["use", "media-video/mpv", "--rm"])
            self.assertNotIn("media-video/mpv", puse.read_text(encoding="utf-8"))

            self._run_mix(ctx, "mybox", ["service", "enable", "docker"])
            self._run_mix(ctx, "mybox", ["service", "disable", "docker"])
            self._run_mix(ctx, "mybox", ["service", "enable", "gpg-agent.socket", "--user"])
            self.assertIn("-docker.service", (ctx.garden_root / "hosts" / "mybox" / "services").read_text(encoding="utf-8"))
            self.assertIn("gpg-agent.socket", (ctx.garden_root / "hosts" / "mybox" / "user-services").read_text(encoding="utf-8"))
            self._run_mix(ctx, "mybox", ["service", "rm", "docker"])

            with mock.patch.object(mix_ops, "lookup_gentoo_overlay", side_effect=lambda n: ("git", f"https://example.com/{n}.git")):
                self._run_mix(ctx, "mybox", ["add", "gaming", "--with-overlays"])
            self.assertTrue((ctx.garden_root / "hosts" / "mybox" / "repos.conf" / "steam-overlay.conf").is_file())

            calls: list[list[str]] = []
            with (
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, {"app-misc/mc", "app-misc/neofetch", "cross-aarch64-unknown-linux-gnu/gcc"}, [])),
                mock.patch.object(portage, "apply_portage", return_value=True),
                mock.patch.object(system, "run", side_effect=lambda cmd, **kw: calls.append(cmd)),
            ):
                self._run_mix(ctx, "mybox", ["adopt", "--all", "--apply"])
            self.assertIn(["emerge", "--deselect=y", "app-misc/neofetch"], calls)

            insp_hard = self._run_mix(ctx, "mybox", ["inspect", "hardening"])
            self.assertIn("/etc/nftables.conf", insp_hard)
            self.assertNotIn(".tmpl", insp_hard)
            list_out = self._run_mix(ctx, "mybox", ["list", "--tier", "core", "--pure"])
            self.assertIn("base", list_out)
            self.assertNotIn("gaming", list_out)
            with mock.patch.object(mix_ops, "search_packages", return_value=[("gui-wm/gamescope", "Micro-compositor")]):
                self.assertIn("[mixin: gaming]", self._run_mix(ctx, "mybox", ["search", "gamescope"]))

    def test_host_draft_transactional_user_services_network_and_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "mybox", arch="amd64")
            spec = system.resolve_host(ctx, "mybox")
            parent_before = (spec.prof_dir / "parent").read_text(encoding="utf-8")

            (spec.prof_dir / "package.use").write_text("media-video/mpv dvd\n", encoding="utf-8")
            (spec.host_dir / "repos.conf").mkdir(parents=True, exist_ok=True)
            (spec.host_dir / "repos.conf" / "hgov.conf").write_text(
                "[hgov]\nlocation = /var/db/repos/hgov\nsync-type = mercurial\nsync-uri = https://hg.example.com/hgov\n",
                encoding="utf-8",
            )

            draft = draft_lib.HostDraft.load(ctx, spec)
            self.assertEqual(draft.diff_lines(), [])
            self.assertEqual(draft.orig_overlays["hgov"], ("mercurial", "https://hg.example.com/hgov"))
            self.assertFalse(draft.add_overlay(ctx.garden_repo_name, "git", "https://example.com/bad.git")[0])

            # Reversible mixin / service / user-service toggles yield ZERO diff when undone
            draft.toggle_mixin("base")
            draft.toggle_mixin("base")
            draft.toggle_service("docker.service")
            draft.toggle_service("docker.service")
            draft.toggle_service("gpg-agent.socket", user=True)
            draft.toggle_service("gpg-agent.socket", user=True)
            self.assertEqual(draft.diff_lines(), [])

            # Stage full suite of draft edits (including user-services & host.toml network!)
            draft.toggle_mixin_package("gaming", "gui-wm/gamescope")
            draft.toggle_mixin_package("tools", "net-misc/telnet-bsd")
            self.assertTrue(draft.add_overlay("custom", "git", "https://example.com/custom.git")[0])
            self.assertTrue(draft.add_host_package("app-misc/foo::custom")[0])
            self.assertTrue(draft.set_use_flags("media-video/mpv", "vaapi -dvd")[0])
            draft.toggle_service("docker.service")
            draft.toggle_service("gpg-agent.socket", user=True)
            self.assertFalse(draft.set_ssh_port("99999")[0])
            self.assertTrue(draft.set_ssh_port("2222")[0])
            self.assertTrue(draft.set_open_ports("tcp", "80, 443")[0])
            self.assertTrue(draft.set_open_ports("udp", "51820")[0])
            draft.toggle_forward_policy()

            # Disk is untouched before commit!
            self.assertEqual((spec.prof_dir / "parent").read_text(encoding="utf-8"), parent_before)
            self.assertFalse((spec.host_dir / "host.toml").exists())

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                res = draft.commit(ctx, spec)
            self.assertNotIn("Removed package.use", buf.getvalue())
            self.assertTrue(res["changed_portage"] and res["changed_services"] and res["changed_etc"])

            self.assertIn("gpg-agent.socket", (spec.host_dir / "user-services").read_text(encoding="utf-8"))
            host_toml = (spec.host_dir / "host.toml").read_text(encoding="utf-8")
            self.assertIn("ssh_port = 2222", host_toml)
            self.assertIn("open_tcp_ports = [80, 443]", host_toml)
            self.assertIn("open_udp_ports = [51820]", host_toml)
            self.assertIn('forward_policy = "accept"', host_toml)
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

            # Reload draft, reset all network fields back to defaults -> commit deletes host.toml cleanly!
            draft2 = draft_lib.HostDraft.load(ctx, spec)
            self.assertEqual((draft2.ssh_port, draft2.open_tcp, draft2.open_udp, draft2.fwd_policy), (2222, ["80", "443"], ["51820"], "accept"))
            for f in ("ssh_port", "open_tcp", "open_udp", "forward_policy"):
                draft2.reset_network_field(f)
            with contextlib.redirect_stdout(io.StringIO()):
                draft2.commit(ctx, spec)
            self.assertFalse((spec.host_dir / "host.toml").exists())

            self.assertEqual(mix_tui.clip("你好世界", 5), "你好…")
            self.assertEqual(mix_tui.clip("abc", 10), "abc")

            # Smart 3-state USE picker cycle always flips away from ebuild default on first Space
            self.assertEqual(mix_tui.cycle_use_override(None, default_on=True), False)
            self.assertEqual(mix_tui.cycle_use_override(False, default_on=True), True)
            self.assertEqual(mix_tui.cycle_use_override(True, default_on=True), None)
            self.assertEqual(mix_tui.cycle_use_override(None, default_on=False), True)
            self.assertEqual(mix_tui.cycle_use_override(True, default_on=False), False)
            self.assertEqual(mix_tui.cycle_use_override(False, default_on=False), None)

            # metadata.xml parser preserves inline <pkg> text cleanly & PMS pre-release version order
            meta = Path(tmp) / "metadata.xml"
            meta.write_text(
                "<pkgmetadata><use><flag name='archive'>Support via <pkg>app-arch/libarchive</pkg></flag></use></pkgmetadata>",
                encoding="utf-8",
            )
            self.assertEqual(portage._parse_metadata_use_desc(meta), {"archive": "Support via app-arch/libarchive"})
            self.assertLess(portage._ver_key("2.8.0_beta1"), portage._ver_key("2.8.0"))
            self.assertLess(portage._ver_key("2.8.0"), portage._ver_key("2.8.0_p1"))

    def _make_unified_host_ctx(self, base: Path, host: str = "unibox"):
        from locezos.context import Context

        fw = make_temp_repo(base / "locezos")
        (fw / "profiles" / "mixins" / "tools" / "packages").write_text("app-misc/mc\nnet-misc/telnet-bsd\n", encoding="utf-8")
        (fw / "profiles" / "mixins" / "gaming" / "packages").write_text(
            "app-i18n/librime\napp-i18n/librime-lua\ngames-action/minecraft-launcher\ngui-wm/gamescope\n",
            encoding="utf-8",
        )
        (fw / "profiles" / "mixins" / "gaming" / "package.use").write_text(
            "games-action/minecraft-launcher bwrap\ngui-wm/gamescope pipewire\n",
            encoding="utf-8",
        )
        (fw / "profiles" / "mixins" / "gaming" / "package.accept_keywords").write_text(
            "# Gaming unstable\napp-i18n/librime ~amd64\napp-i18n/librime-lua ~amd64\n>=gui-wm/gamescope-3.17 ~amd64\ngui-wm/gamescope ~amd64\n",
            encoding="utf-8",
        )
        garden = make_temp_repo(base / "my-blooms", repo_name="my-blooms", with_mixins=False)
        hdir = garden / "hosts" / host
        hdir.mkdir(parents=True)
        (hdir / "host.toml").write_text(
            '[host]\narch = "amd64"\nbase_profile = "gentoo:default/linux/amd64/23.0/systemd"\nmixins = ["binpkg", "base", "tools"]\n\n'
            '[hardware]\ncpu_flags = ["aes", "avx2"]\nmake_jobs = 8\nemerge_jobs = 4\nv3 = true\nbinhost = "official"\n\n'
            '[portage]\npackages = ["app-editors/neovim"]\n'
            '[portage.use]\n"media-video/mpv" = ["dvd"]\n'
            '[portage.make_conf]\nFEATURES = "candy"\n\n'
            '[services]\nenable = ["sshd.service"]\n'
            '[services.eselect]\npinentry = "pinentry-qt6"\n\n'
            '[system]\nhostname = "unibox"\ntimezone = "Asia/Tokyo"\nlocale = "en_US.UTF-8"\nkeymap = "us"\n\n'
            '[users.alice]\ngroups = ["wheel"]\nshell = "/usr/bin/fish"\nsudo = "wheel"\n\n'
            '[network]\nssh_port = 2222\n\n'
            '[storage]\ntrim = true\nbtrfs_snapshots = "auto"\n\n'
            '[etc."sysctl.d/99-custom.conf"]\ncontent = "vm.swappiness = 10\\n"\nmode = "0644"\n',
            encoding="utf-8",
        )
        return Context(fw, garden)

    def _assert_single_file_and_preserved(self, ctx, host: str, orig: dict) -> dict:
        hdir = ctx.garden_root / "hosts" / host
        self.assertEqual(list(hdir.rglob("*")), [hdir / "host.toml"])
        self.assertFalse((ctx.garden_root / "profiles" / "hosts" / host).exists())
        data = tomllib.loads((hdir / "host.toml").read_text(encoding="utf-8"))
        for sec in ("hardware", "system", "users", "storage", "etc"):
            self.assertEqual(data[sec], orig[sec], f"section [{sec}] was not preserved verbatim")
        self.assertEqual(data["portage"]["make_conf"], orig["portage"]["make_conf"])
        self.assertEqual(data["services"]["eselect"], orig["services"]["eselect"])
        self.assertEqual(grimoire.lint_unified_manifest(data, all_mixins=set(mixins.discover_mixins(ctx)), reserved_repos=ctx.reserved_repos), [])
        self.assertEqual(realm.lint_host_realm(data), [])
        grimoire.compile_host_manifest(ctx, host, data)
        self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])
        return data

    def test_mix_ops_full_crud_on_pure_unified_host_zero_legacy_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = self._make_unified_host_ctx(Path(tmp))
            spec = system.resolve_host(ctx, "unibox")
            orig = grimoire.load_host_toml(spec.host_dir)

            # Native readers on pure unified host (zero legacy files on disk)
            self.assertEqual(mix_ops.detect_host_arch(ctx, spec), "amd64")
            self.assertEqual(mix_ops.read_host_mixins(spec), ["binpkg", "base", "tools"])
            self.assertEqual(mix_ops.read_host_packages(spec), ({"app-editors/neovim"}, set()))
            self.assertEqual(mix_ops.read_host_use_flags(spec), {"media-video/mpv": ["dvd"]})
            self.assertEqual(mix_ops.read_host_services(spec, user=False), {"sshd.service": False})
            self.assertEqual(mix_ops.read_host_services(spec, user=True), {})

            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                # Mixin add (with_overlays=True) & rm
                with mock.patch.object(mix_ops, "lookup_gentoo_overlay", side_effect=lambda n: ("git", f"https://example.invalid/{n}.git")):
                    added_ovs = mix_ops.add_mixin(ctx, spec, "amd64", "desktop-niri", with_overlays=True)
                self.assertEqual(added_ovs, ["guru"])
                self.assertIn("guru", mix_ops.declared_overlays(spec))
                mix_ops.rm_mixin(ctx, spec, "desktop-niri")
                spec = system.resolve_host(ctx, "unibox")

                # Package add (normal + ::overlay), rm (inherited exclusion + host removal), restore
                mix_ops.add_package(ctx, spec, "amd64", "app-misc/fastfetch")
                mix_ops.add_package(ctx, spec, "amd64", "app-misc/coolpkg::guru")
                mix_ops.rm_package(ctx, spec, "net-misc/telnet-bsd")
                self.assertEqual(mix_ops.read_host_packages(spec), ({"app-editors/neovim", "app-misc/fastfetch", "app-misc/coolpkg"}, {"net-misc/telnet-bsd"}))
                data = self._assert_single_file_and_preserved(ctx, "unibox", orig)
                self.assertEqual(data["portage"]["keywords"]["app-misc/coolpkg::guru"], "~amd64")

                mix_ops.add_package(ctx, spec, "amd64", "net-misc/telnet-bsd")
                mix_ops.rm_package(ctx, spec, "app-misc/coolpkg")
                self.assertNotIn("keywords", tomllib.loads((spec.host_dir / "host.toml").read_text(encoding="utf-8"))["portage"])

                # pick_from_mixin writes packages + USE + keywords into host.toml cleanly
                mix_ops.pick_from_mixin(ctx, spec, "gaming", ["gamescope", "librime"])
                data = self._assert_single_file_and_preserved(ctx, "unibox", orig)
                self.assertIn("gui-wm/gamescope", data["portage"]["packages"])
                self.assertIn("app-i18n/librime", data["portage"]["packages"])
                self.assertNotIn("app-i18n/librime-lua", data["portage"]["packages"])
                self.assertEqual(data["portage"]["use"]["gui-wm/gamescope"], ["pipewire"])
                self.assertEqual(data["portage"]["keywords"][">=gui-wm/gamescope-3.17"], "~amd64")

                # USE flags merge, replace, and --rm
                mix_ops.set_use_flags(ctx, spec, "media-video/mpv", ["vaapi", "-dvd"])
                self.assertEqual(mix_ops.read_host_use_flags(spec)["media-video/mpv"], ["-dvd", "vaapi"])
                mix_ops.set_use_flags(ctx, spec, "media-video/mpv", [], remove=True)
                self.assertNotIn("media-video/mpv", mix_ops.read_host_use_flags(spec))

                # System & user services enable, disable, rm
                mix_ops.set_service(ctx, spec, "enable", ["docker"])
                mix_ops.set_service(ctx, spec, "disable", ["docker"])
                mix_ops.set_service(ctx, spec, "enable", ["gpg-agent.socket"], user=True)
                self.assertEqual(mix_ops.read_host_services(spec, user=False), {"sshd.service": False, "docker.service": True})
                self.assertEqual(mix_ops.read_host_services(spec, user=True), {"gpg-agent.socket": False})
                mix_ops.set_service(ctx, spec, "rm", ["docker"])
                self.assertNotIn("docker.service", mix_ops.read_host_services(spec, user=False))

                # Overlay add (--all-keywords) & rm (word-boundary keyword cleanup!)
                mix_ops.add_overlay(ctx, spec, "custom", uri="https://example.invalid/custom.git", all_keywords=True)
                mix_ops.add_package(ctx, spec, "amd64", "app-misc/bar::custom2")
                mix_ops.rm_overlay(ctx, spec, "custom")
                data = self._assert_single_file_and_preserved(ctx, "unibox", orig)
                self.assertNotIn("custom", data["portage"]["overlays"])
                self.assertNotIn("*/*::custom", data["portage"]["keywords"])
                self.assertIn("app-misc/bar::custom2", data["portage"]["keywords"])

                # Network write + reset to defaults NEVER deletes unified host.toml!
                mix_ops.write_host_network_config(ctx, spec, ssh_port=2200, open_tcp_ports=["80", "443"], open_udp_ports=["51820"], forward_policy="accept")
                data = self._assert_single_file_and_preserved(ctx, "unibox", orig)
                self.assertEqual(data["network"], {"ssh_port": 2200, "open_tcp_ports": [80, 443], "open_udp_ports": [51820], "forward_policy": "accept"})
                mix_ops.write_host_network_config(ctx, spec, ssh_port=22, open_tcp_ports=[], open_udp_ports=[], forward_policy="drop")
                data = self._assert_single_file_and_preserved(ctx, "unibox", orig)
                self.assertNotIn("network", data)

    def test_host_draft_full_roundtrip_on_pure_unified_host(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = self._make_unified_host_ctx(Path(tmp))
            spec = system.resolve_host(ctx, "unibox")
            orig = grimoire.load_host_toml(spec.host_dir)
            raw_before = (spec.host_dir / "host.toml").read_text(encoding="utf-8")

            draft = draft_lib.HostDraft.load(ctx, spec)
            self.assertEqual(draft.diff_lines(), [])
            self.assertEqual(draft.host_arch, "amd64")
            self.assertEqual(draft.mixins, ["binpkg", "base", "tools"])
            self.assertEqual(draft.added, {"app-editors/neovim"})
            self.assertEqual(draft.use_rules, {"media-video/mpv": ["dvd"]})
            self.assertEqual(draft.services, {"sshd.service": False})
            self.assertEqual(draft.ssh_port, 2222)

            # Reversible toggles produce exact zero diff
            draft.toggle_mixin("tools")
            draft.toggle_mixin("tools")
            draft.toggle_service("docker.service")
            draft.toggle_service("docker.service")
            draft.toggle_service("gpg-agent.socket", user=True)
            draft.toggle_service("gpg-agent.socket", user=True)
            self.assertEqual(draft.diff_lines(), [])

            # Stage full suite of mutations across all 6 Mix Studio tabs
            draft.toggle_mixin("dev")
            draft.remove_or_restore_host_override("app-editors/neovim", is_excluded=False)
            draft.toggle_mixin_package("tools", "net-misc/telnet-bsd")
            self.assertTrue(draft.add_overlay("custom", "git", "https://example.invalid/custom.git")[0])
            self.assertTrue(draft.add_host_package("app-misc/foo::custom")[0])
            self.assertTrue(draft.set_use_flags("media-video/mpv", "vaapi -dvd", replace=True)[0])
            draft.toggle_service("docker.service")
            draft.toggle_service("gpg-agent.socket", user=True)
            self.assertTrue(draft.set_ssh_port("2200")[0])
            self.assertTrue(draft.set_open_ports("tcp", "80, 443")[0])
            self.assertTrue(draft.set_open_ports("udp", "51820")[0])
            draft.toggle_forward_policy()

            # Zero disk writes before commit!
            self.assertEqual((spec.host_dir / "host.toml").read_text(encoding="utf-8"), raw_before)

            with contextlib.redirect_stdout(io.StringIO()):
                res = draft.commit(ctx, spec)
            self.assertTrue(res["changed_portage"] and res["changed_services"] and res["changed_etc"])
            self._assert_single_file_and_preserved(ctx, "unibox", orig)

            # Exact round-trip faithfulness: HostDraft.load(commit(d)) == d with zero dirty diff!
            reloaded = draft_lib.HostDraft.load(ctx, system.resolve_host(ctx, "unibox"))
            self.assertEqual(reloaded.diff_lines(), [])
            self.assertEqual(reloaded.mixins, draft.mixins)
            self.assertEqual(reloaded.added, draft.added)
            self.assertEqual(reloaded.excluded, draft.excluded)
            self.assertEqual(reloaded.use_rules, draft.use_rules)
            self.assertEqual(reloaded.services, draft.services)
            self.assertEqual(reloaded.user_services, draft.user_services)
            self.assertEqual(reloaded.overlays, draft.overlays)
            self.assertEqual(
                (reloaded.ssh_port, reloaded.open_tcp, reloaded.open_udp, reloaded.fwd_policy, reloaded.explicit_fwd),
                (draft.ssh_port, draft.open_tcp, draft.open_udp, draft.fwd_policy, draft.explicit_fwd),
            )

            # Restore excluded pkg, remove overlay + pkg, reset network defaults -> still pure single-file!
            reloaded.toggle_mixin_package("tools", "net-misc/telnet-bsd")
            reloaded.remove_or_restore_host_override("app-misc/foo", is_excluded=False)
            reloaded.remove_overlay("custom")
            for f in ("ssh_port", "open_tcp", "open_udp", "forward_policy"):
                reloaded.reset_network_field(f)
            with contextlib.redirect_stdout(io.StringIO()):
                reloaded.commit(ctx, system.resolve_host(ctx, "unibox"))
            self._assert_single_file_and_preserved(ctx, "unibox", orig)
            reloaded2 = draft_lib.HostDraft.load(ctx, system.resolve_host(ctx, "unibox"))
            self.assertEqual(reloaded2.diff_lines(), [])
            self.assertEqual((reloaded2.added, reloaded2.excluded, reloaded2.overlays, reloaded2.ssh_port), (set(), set(), {}, 22))


if __name__ == "__main__":
    unittest.main()
