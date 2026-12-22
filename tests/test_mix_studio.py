"""Unit tests for `locezos mix`, `mix_ops`, transactional `HostDraft` & TUI modal helpers."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from locezos import cli, draft as draft_lib, mix, mix_ops, mix_tui, mixins, portage, system

from helpers import make_host_ctx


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


if __name__ == "__main__":
    unittest.main()
