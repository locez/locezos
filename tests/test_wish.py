"""Hermetic unit & headless MockWin TUI tests for `locezos wish` (`src/locezos/wish.py`)."""

from __future__ import annotations

import contextlib
import curses
import io
import sys
import tempfile
import tomllib
from types import SimpleNamespace
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from locezos import cli, grimoire, hardware, mix_ops, mixins, realm, system, wish
from locezos.context import Context

from helpers import DEFAULT_AMD64_VM_HW, make_temp_repo


def _disp_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


class MockWin:
    """Strict headless curses window enforcing terminal bounds & bottom-right corner safety."""

    def __init__(self, rows: int = 30, cols: int = 100, keys: list[object] | None = None) -> None:
        self.rows, self.cols = rows, cols
        self.keys = list(keys or [])
        self.lines: dict[int, list[tuple[int, str, int]]] = {}
        self.refreshes = 0
        self.keypad_enabled = False

    def getmaxyx(self) -> tuple[int, int]:
        return self.rows, self.cols

    def erase(self) -> None:
        self.lines.clear()

    def keypad(self, flag: bool) -> None:
        self.keypad_enabled = bool(flag)

    def addstr(self, y: int, x: int, text: str, attr: int = 0) -> None:
        if y < 0 or y >= self.rows or x < 0 or x >= self.cols:
            raise curses.error(f"out of bounds ({y}, {x}) on {self.rows}x{self.cols}")
        w = _disp_width(text)
        limit = self.cols - 1 if y == self.rows - 1 else self.cols
        if x + w > limit:
            raise curses.error(f"overflow on row {y}: x={x} + w={w} > limit={limit} ({text!r})")
        self.lines.setdefault(y, []).append((x, text, attr))

    def refresh(self) -> None:
        self.refreshes += 1

    def get_wch(self) -> object:
        return self.keys.pop(0) if self.keys else "q"

    def text(self) -> str:
        return "\n".join(" ".join(t for _, t, _ in self.lines[y]) for y in sorted(self.lines))


def _make_wish_garden(base: Path, *, split: bool = True) -> Context:
    fw = make_temp_repo(base / "locezos")
    (fw / "profiles" / "mixins" / "boot-uki").mkdir(parents=True, exist_ok=True)
    m_toml = fw / "profiles" / "mixins.toml"
    if "[boot-uki]" not in m_toml.read_text(encoding="utf-8"):
        with m_toml.open("a", encoding="utf-8") as fh:
            fh.write('\n[boot-uki]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "UKI + systemd-boot"\n')
    if not split:
        return Context(fw, fw, prog="locezos", brand="LocezOS")
    garden = make_temp_repo(base / "my-blooms", repo_name="my-blooms", with_mixins=False)
    (garden / "profiles" / "mixins" / "starlight").mkdir(parents=True, exist_ok=True)
    (garden / "profiles" / "mixins.toml").write_text(
        '[starlight]\ntier = "garden"\narches = ["amd64", "arm64"]\nsummary = "星光花园自定义模块"\n',
        encoding="utf-8",
    )
    (garden / "profiles" / "presets.toml").write_text(
        '[workstation]\nmixins = ["binpkg", "boot-uki", "base", "tools", "dev", "starlight"]\n'
        'summary = "现代工作站 · 开发者星光花语配方"\n',
        encoding="utf-8",
    )
    return Context(fw, garden, prog="locezos", brand="LocezOS")


def _feed(app: wish.WishWizardApp, seq: list[object]) -> list[str | None]:
    results: list[str | None] = []
    for ch in seq:
        results.append(app.step_key(ch))
        app.draw()
    return results


class TestWishPureModelAndValidation(unittest.TestCase):
    def test_cjk_clip_and_pad_invariants(self) -> None:
        samples = [
            "plain ascii text",
            "✿ 花语配方 · 星象预览 ✿",
            "line1\nline2\twith\rcrlf",
            "你好世界hello世界",
            "你",
            "",
        ]
        for raw in samples:
            for width in (0, 1, 2, 3, 5, 8, 15, 40):
                clipped = wish.clip(raw, width)
                self.assertLessEqual(_disp_width(clipped), width)
                for ctrl in ("\n", "\r", "\t"):
                    self.assertNotIn(ctrl, clipped)
                padded = wish.pad(raw, width)
                self.assertEqual(_disp_width(padded), width)
        self.assertEqual(wish.clip("你好世界", 5), "你好…")
        self.assertEqual(wish.clip("你", 1), "")
        self.assertEqual(wish.pad("你", 1), " ")

    def test_detect_timezone_and_ssh_pubkey_hermetic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            tz_file = base / "timezone"
            tz_file.write_text("Asia/Tokyo\n", encoding="utf-8")
            self.assertEqual(wish.detect_timezone(tz_file, base / "missing"), "Asia/Tokyo")

            # Reject path traversal in /etc/timezone and fall back to /etc/localtime symlink
            tz_file.write_text("../etc/passwd\n", encoding="utf-8")
            zi = base / "usr" / "share" / "zoneinfo" / "America" / "New_York"
            zi.parent.mkdir(parents=True)
            zi.write_text("TZ", encoding="utf-8")
            lt = base / "localtime"
            lt.symlink_to(zi)
            self.assertEqual(wish.detect_timezone(tz_file, lt), "America/New_York")
            self.assertEqual(wish.detect_timezone(base / "no-tz", base / "no-lt"), "UTC")

            # SSH key detection from tempdir ~/.ssh and agent fallback
            ssh_dir = base / "home" / ".ssh"
            ssh_dir.mkdir(parents=True)
            pub = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKeyExample alice@starlight"
            (ssh_dir / "id_ed25519.pub").write_text(f"# comment\n{pub}\n", encoding="utf-8")
            self.assertEqual(wish.detect_ssh_pubkey(home=base / "home", check_agent=False), pub)
            self.assertEqual(wish.detect_ssh_pubkey(home=base / "empty-home", check_agent=False), "")

            fake_agent = SimpleNamespace(returncode=0, stdout="The agent has no identities.\n")
            with mock.patch("shutil.which", return_value="/usr/bin/ssh-add"), mock.patch.object(system, "run", return_value=fake_agent):
                self.assertEqual(wish.detect_ssh_pubkey(home=base / "home", check_agent=True), pub)
            agent_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAgentKey bob@box"
            with mock.patch("shutil.which", return_value="/usr/bin/ssh-add"), mock.patch.object(system, "run", return_value=SimpleNamespace(returncode=0, stdout=f"{agent_key}\n")):
                self.assertEqual(wish.detect_ssh_pubkey(home=base / "home", check_agent=True), agent_key)

    def test_draft_dynamic_presets_mixins_arch_and_validation_purity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _make_wish_garden(Path(tmp), split=True)
            with mock.patch.object(hardware, "probe_hardware", return_value=DEFAULT_AMD64_VM_HW) as probe_mock:
                d_port = wish.WishDraft.create(ctx, host_name="vps01", portable=True, arch="amd64", detect_env=False)
                probe_mock.assert_not_called()
                self.assertIsNone(d_port.hw)
                self.assertIn("workstation", d_port.presets)
                self.assertIn("starlight", d_port.available_mixins)
                self.assertEqual(d_port.validate(), [])

                d_live = wish.WishDraft.create(ctx, host_name="mybox", portable=False, arch="amd64", detect_env=False)
                if d_live.arch == d_live.native_arch:
                    probe_mock.assert_called_once()
                    self.assertEqual(d_live.hw, DEFAULT_AMD64_VM_HW)

            # Preset switching & mixin toggling
            ok, _ = d_port.set_preset("workstation")
            self.assertTrue(ok)
            self.assertIn("boot-uki", d_port.selected_mixins())
            self.assertIn("starlight", d_port.selected_mixins())
            self.assertFalse(d_port.has_custom_mixins())

            ok, _ = d_port.toggle_mixin("zram")
            self.assertTrue(ok)
            self.assertTrue(d_port.has_custom_mixins())
            self.assertIn("zram", d_port.selected_mixins())
            ok, _ = d_port.toggle_mixin("zram")
            self.assertTrue(ok)
            self.assertFalse(d_port.has_custom_mixins())

            # Switching to arm64 forces portable mode and blocks amd64-only 'gaming'
            d_port.native_arch = "amd64"
            self.assertTrue(d_port.set_arch("arm64")[0])
            self.assertTrue(d_port.portable)
            self.assertFalse(d_port.toggle_portable()[0])
            self.assertFalse(d_port.toggle_mixin("gaming")[0])

            # Field validations
            for key, bad_vals in (
                ("host_name", ("", "common", "../bad", "bad host", "bad\nname")),
                ("timezone", ("", "../UTC", "/UTC", "Asia/Tokyo/")),
                ("locale", ("", "en US", "en_US;rm")),
                ("keymap", ("", "us key", "../us")),
                ("username", ("root", "Alice", "1bad", "a;b")),
                ("user_shell", ("", "fish", "/bin/sh -c x")),
                ("sudo_mode", ("", "root", "all")),
                ("ssh_pubkey", ("not-a-key", "github:-bad", "ssh-ed25519 AAAA\nevil")),
                ("ssh_port", ("0", "65536", "22-25", "abc", True)),
            ):
                for bad in bad_vals:
                    self.assertFalse(d_port.set_field(key, bad)[0], f"{key} unexpectedly accepted {bad!r}")

            for key, good in (
                ("host_name", "nebula-01"),
                ("timezone", "Asia/Tokyo"),
                ("locale", "en_US.UTF-8"),
                ("keymap", "us"),
                ("username", "alice"),
                ("user_shell", "/usr/bin/fish"),
                ("sudo_mode", "nopasswd"),
                ("ssh_pubkey", "github:locez"),
                ("ssh_port", "2222"),
            ):
                self.assertTrue(d_port.set_field(key, good)[0], f"{key} rejected valid {good!r}")
            self.assertEqual(d_port.validate(), [])

            # validate() is pure and rejects untrimmed/invalid manual mutations without mutating draft
            d_port.host_name = " bad "
            self.assertTrue(d_port.validate())
            self.assertEqual(d_port.host_name, " bad ")

    def test_render_host_toml_escaping_and_sections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _make_wish_garden(Path(tmp), split=True)
            d = wish.WishDraft.create(ctx, host_name="star", preset="workstation", arch="amd64", portable=True, detect_env=False)
            d.set_field("timezone", "Asia/Shanghai")
            d.set_field("username", "alice")
            d.set_field("sudo_mode", "wheel")
            d.set_field("ssh_pubkey", 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest "quoted" \\ comment')
            d.set_field("ssh_port", 2222)

            rendered = wish.render_host_toml(d)
            parsed = tomllib.loads(rendered)
            self.assertEqual(parsed["host"]["arch"], "amd64")
            self.assertIn("boot-uki", parsed["host"]["mixins"])
            self.assertEqual(parsed["hardware"]["binhost"], "official")
            self.assertEqual(parsed["system"]["hostname"], "star")
            self.assertEqual(parsed["system"]["timezone"], "Asia/Shanghai")
            self.assertEqual(parsed["system"]["kernel"], "uki")
            self.assertEqual(parsed["users"]["alice"]["groups"], ["wheel"])
            self.assertEqual(parsed["users"]["alice"]["sudo"], "wheel")
            self.assertEqual(parsed["users"]["alice"]["shell"], "/usr/bin/fish")
            self.assertEqual(parsed["users"]["alice"]["ssh_keys"], ['ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest "quoted" \\ comment'])
            self.assertEqual(parsed["network"]["ssh_port"], 2222)
            self.assertEqual(parsed["storage"], {"trim": True, "btrfs_snapshots": "auto"})
            self.assertEqual(grimoire.lint_unified_manifest(parsed, all_mixins=set(d.available_mixins), reserved_repos=ctx.reserved_repos), [])
            self.assertEqual(realm.lint_host_realm(parsed), [])

            # Classic mode omits [host]/[hardware]/[storage] and emits realm + network only
            d_classic = wish.WishDraft.create(ctx, host_name="star", preset="workstation", arch="amd64", portable=True, detect_env=False, classic=True)
            d_classic.set_field("username", "alice")
            parsed_classic = tomllib.loads(wish.render_host_toml(d_classic))
            self.assertFalse(grimoire.is_unified_data(parsed_classic))
            self.assertNotIn("host", parsed_classic)
            self.assertEqual(parsed_classic["system"]["kernel"], "uki")
            self.assertEqual(realm.lint_host_realm(parsed_classic), [])

            # Without username: omits [users] cleanly; with sudo=none: omits groups
            d.set_field("username", "")
            parsed_no_user = tomllib.loads(wish.render_host_toml(d))
            self.assertNotIn("users", parsed_no_user)
            d.set_field("username", "bob")
            d.set_field("sudo_mode", "none")
            d.set_field("ssh_pubkey", "")
            parsed_bob = tomllib.loads(wish.render_host_toml(d))
            self.assertNotIn("groups", parsed_bob["users"]["bob"])
            self.assertNotIn("ssh_keys", parsed_bob["users"]["bob"])


class TestWishApplyAndNonInteractive(unittest.TestCase):
    def test_apply_wish_creates_valid_lint_clean_split_garden_host(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _make_wish_garden(Path(tmp), split=True)
            d = wish.WishDraft.create(ctx, host_name="starbox", preset="server", arch="amd64", portable=True, mirror="ustc", detect_env=False)
            d.toggle_mixin("zram")
            d.toggle_mixin("boot-uki")
            d.set_field("timezone", "Asia/Tokyo")
            d.set_field("username", "alice")
            d.set_field("ssh_pubkey", "github:locez")
            d.set_field("ssh_port", 2222)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                host_toml = wish.apply_wish(ctx, d)

            # Default wish creates ONLY hosts/starbox/host.toml (zero legacy profile/host clutter!)
            self.assertEqual(host_toml, ctx.garden_root / "hosts" / "starbox" / "host.toml")
            self.assertEqual(list((ctx.garden_root / "hosts" / "starbox").rglob("*")), [host_toml])
            self.assertFalse((ctx.garden_root / "profiles" / "hosts" / "starbox").exists())
            self.assertTrue(grimoire.is_unified_host(ctx.garden_root / "hosts" / "starbox"))

            parsed = tomllib.loads(host_toml.read_text(encoding="utf-8"))
            self.assertEqual(parsed["host"]["arch"], "amd64")
            self.assertIn("zram", parsed["host"]["mixins"])
            self.assertIn("boot-uki", parsed["host"]["mixins"])
            self.assertEqual(parsed["hardware"]["binhost"], "ustc")
            self.assertEqual(parsed["hardware"]["gentoo_mirror"], "ustc")
            self.assertEqual(parsed["system"], {"hostname": "starbox", "timezone": "Asia/Tokyo", "locale": "en_US.UTF-8", "keymap": "us", "kernel": "uki"})
            self.assertEqual(parsed["users"]["alice"]["ssh_keys"], ["github:locez"])
            self.assertEqual(parsed["network"]["ssh_port"], 2222)
            self.assertEqual(parsed["storage"], {"trim": True, "btrfs_snapshots": "auto"})

            # Unified manifest lint + realm lint + compilation + repo lint all pass with 0 issues!
            self.assertEqual(grimoire.lint_unified_manifest(parsed, all_mixins=set(d.available_mixins), reserved_repos=ctx.reserved_repos), [])
            self.assertEqual(realm.lint_host_realm(parsed), [])
            compiled = grimoire.compile_host_manifest(ctx, "starbox", parsed)
            parent_text = compiled.profile_files["parent"].decode("utf-8")
            self.assertIn("locezos:mixins/zram", parent_text)
            self.assertIn("locezos:mixins/boot-uki", parent_text)
            self.assertIn("mirrors.ustc.edu.cn", compiled.portage_files["make.conf"].decode("utf-8"))
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

            # Cross-module etc templates pick up ssh_port = 2222 from generated unified host.toml
            spec = system.resolve_host(ctx, "starbox")
            etc_map = system.collect_etc_map(spec)
            nft = system.read_etc_content(ctx, spec, etc_map[Path("nftables.conf")]).decode("utf-8")
            self.assertIn("tcp dport { 2222 } accept", nft)

            # Unified wish with_overlays=True writes overlays into [portage.overlays] only (no repos.conf files)
            d_ov = wish.WishDraft.create(ctx, host_name="niribox", preset="minimal", arch="amd64", portable=True, detect_env=False)
            d_ov.toggle_mixin("desktop-niri")
            d_ov.with_overlays = True
            with (
                mock.patch.object(mix_ops, "lookup_gentoo_overlay", side_effect=lambda n: ("git", f"https://example.invalid/{n}.git")),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                ov_toml = wish.apply_wish(ctx, d_ov)
            self.assertEqual(list((ctx.garden_root / "hosts" / "niribox").rglob("*")), [ov_toml])
            ov_parsed = tomllib.loads(ov_toml.read_text(encoding="utf-8"))
            self.assertEqual(ov_parsed["portage"]["overlays"]["guru"], "https://example.invalid/guru.git")
            self.assertEqual(grimoire.lint_unified_manifest(ov_parsed, all_mixins=set(d_ov.available_mixins), reserved_repos=ctx.reserved_repos), [])
            self.assertEqual(realm.lint_host_realm(ov_parsed), [])
            ov_compiled = grimoire.compile_host_manifest(ctx, "niribox", ov_parsed)
            self.assertIn("repos.conf/guru.conf", ov_compiled.portage_files)

            # Re-applying without force fails cleanly; force=True succeeds
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                wish.apply_wish(ctx, d, force=False)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                wish.apply_wish(ctx, d, force=True)

    def test_apply_wish_classic_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _make_wish_garden(Path(tmp), split=True)
            args_classic = SimpleNamespace(
                host="classicbox", preset="server", arch="amd64", portable=True,
                binhost="ustc", username="alice", timezone="Asia/Tokyo", ssh_port=2222,
                ssh_key="github:locez", non_interactive=True, classic=True, force=False,
            )
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                wish.cmd_wish(ctx, args_classic)

            hdir = ctx.garden_root / "hosts" / "classicbox"
            pdir = ctx.garden_root / "profiles" / "hosts" / "classicbox"
            self.assertFalse(grimoire.is_unified_host(hdir))
            self.assertTrue((pdir / "parent").is_file())
            self.assertTrue((hdir / "make.conf").is_file())
            self.assertIn("mirrors.ustc.edu.cn", (hdir / "make.conf").read_text(encoding="utf-8"))
            parsed = tomllib.loads((hdir / "host.toml").read_text(encoding="utf-8"))
            self.assertNotIn("host", parsed)
            self.assertEqual(parsed["system"]["hostname"], "classicbox")
            self.assertEqual(parsed["network"]["ssh_port"], 2222)
            self.assertEqual(realm.lint_host_realm(parsed), [])
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

    def test_apply_wish_probed_hardware_and_invalid_guard_zero_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _make_wish_garden(Path(tmp), split=False)
            low_ram_hw = hardware.HardwareProfile(
                arch="amd64", cpu_threads=4, cpu_vendor="AuthenticAMD",
                cpu_flags_line='CPU_FLAGS_X86="aes avx2"', x86_64_v3=True, ram_gib=2.0,
                is_vm=True, is_container=False, gpu_vendors=(), video_cards=(),
                has_battery=False, has_bluetooth=False, has_wifi=False, is_efi=True,
            )
            with (
                mock.patch.object(hardware, "probe_hardware", return_value=low_ram_hw),
                mock.patch.object(system, "detect_arch", return_value=("amd64", True)),
                mock.patch("socket.gethostname", return_value="other-host"),
            ):
                d = wish.WishDraft.create(ctx, host_name="smallvps", preset="server", arch="amd64", portable=False, detect_env=False)
                prev = wish.build_preview(ctx, d)
                self.assertIn("zram", prev["effective_mixins"])  # type: ignore[operator]
                self.assertEqual(prev["target_files"], ["hosts/smallvps/host.toml"])
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    ht = wish.apply_wish(ctx, d)
                self.assertEqual(list((ctx.garden_root / "hosts" / "smallvps").rglob("*")), [ht])
                self.assertFalse((ctx.garden_root / "profiles" / "hosts" / "smallvps").exists())
                parsed = tomllib.loads(ht.read_text(encoding="utf-8"))
                self.assertIn("zram", parsed["host"]["mixins"])
                self.assertEqual(parsed["hardware"]["cpu_flags"], ["aes", "avx2"])
                self.assertTrue(parsed["hardware"]["v3"])
                self.assertEqual(grimoire.lint_unified_manifest(parsed, all_mixins=set(d.available_mixins), reserved_repos=ctx.reserved_repos), [])
                self.assertEqual(realm.lint_host_realm(parsed), [])
                compiled = grimoire.compile_host_manifest(ctx, "smallvps", parsed)
                self.assertIn("../../mixins/zram", compiled.profile_files["parent"].decode("utf-8"))
                self.assertIn('CPU_FLAGS_X86="aes avx2"', compiled.profile_files["make.defaults"].decode("utf-8"))

            # Invalid draft raises ValueError before creating any files
            bad = wish.WishDraft.create(ctx, host_name="common", preset="server", arch="amd64", portable=True, detect_env=False)
            with self.assertRaises(ValueError):
                wish.apply_wish(ctx, bad)
            self.assertFalse((ctx.garden_root / "hosts" / "common" / "host.toml").exists())

    def test_cmd_wish_non_interactive_and_non_tty_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _make_wish_garden(Path(tmp), split=True)
            args_ni = SimpleNamespace(
                host="edge01", preset="workstation", arch="amd64", portable=True,
                binhost="tuna", username="alice", timezone="UTC", ssh_port=2200,
                ssh_key="github:locez", non_interactive=True, force=False,
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                wish.cmd_wish(ctx, args_ni)
            self.assertTrue((ctx.garden_root / "hosts" / "edge01" / "host.toml").is_file())
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

            # Non-TTY fallback: never invokes curses, guides user cleanly, writes ZERO files
            args_notty = SimpleNamespace(host="phantom", preset="server", arch="amd64", portable=True, non_interactive=False)
            out = io.StringIO()
            fake_tty = SimpleNamespace(isatty=lambda: False)
            with (
                mock.patch.object(sys, "stdin", fake_tty),
                mock.patch.object(sys, "stdout", out),
                mock.patch.object(wish, "run_wish_tui") as tui_mock,
            ):
                wish.cmd_wish(ctx, args_notty)
            tui_mock.assert_not_called()
            self.assertIn("--non-interactive", out.getvalue())
            self.assertFalse((ctx.garden_root / "hosts" / "phantom").exists())

            # Interactive TTY dispatch: cancel touches zero files; cast materializes host
            tty_in = SimpleNamespace(isatty=lambda: True)
            class _TtyBuf(io.StringIO):
                def isatty(self) -> bool:
                    return True
            with (
                mock.patch.object(sys, "stdin", tty_in),
                mock.patch.object(sys, "stdout", _TtyBuf()),
                mock.patch.object(wish, "run_wish_tui", return_value="cancel"),
            ):
                wish.cmd_wish(ctx, SimpleNamespace(host="ghost", preset="server", arch="amd64", portable=True))
            self.assertFalse((ctx.garden_root / "hosts" / "ghost").exists())

            with (
                mock.patch.object(sys, "stdin", tty_in),
                mock.patch.object(sys, "stdout", _TtyBuf()),
                mock.patch.object(wish, "run_wish_tui", return_value="cast"),
            ):
                wish.cmd_wish(ctx, SimpleNamespace(host="aurora", preset="server", arch="amd64", portable=True))
            self.assertTrue((ctx.garden_root / "hosts" / "aurora" / "host.toml").is_file())

            # Invalid CLI override exits cleanly via ui.die
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                wish.cmd_wish(ctx, SimpleNamespace(host="badport", preset="server", arch="amd64", portable=True, ssh_port=99999, non_interactive=True))
            self.assertEqual(cm.exception.code, 1)

    def test_cmd_seed_host_routing_tty_scripted_and_conflict_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _make_wish_garden(Path(tmp), split=True)
            parser = cli.build_parser()
            tty_in = SimpleNamespace(isatty=lambda: True)
            notty_in = SimpleNamespace(isatty=lambda: False)

            class _TtyBuf(io.StringIO):
                def isatty(self) -> bool:
                    return True

            # 1. Interactive TTY without scripted flags launches wish TUI (cancel writes nothing; cast writes unified host.toml)
            with (
                mock.patch.object(sys, "stdin", tty_in),
                mock.patch.object(sys, "stdout", _TtyBuf()),
                mock.patch.object(wish, "run_wish_tui", return_value="cancel") as m_tui,
            ):
                wish.cmd_seed_host(ctx, cli.parse_cli_args(parser, ["seed", "host", "ttyghost", "--portable"]))
            m_tui.assert_called_once()
            self.assertFalse((ctx.garden_root / "hosts" / "ttyghost").exists())

            with (
                mock.patch.object(sys, "stdin", tty_in),
                mock.patch.object(sys, "stdout", _TtyBuf()),
                mock.patch.object(wish, "run_wish_tui", return_value="cast") as m_tui2,
            ):
                wish.cmd_seed_host(ctx, cli.parse_cli_args(parser, ["seed", "host", "ttycast", "--portable"]))
            m_tui2.assert_called_once()
            self.assertTrue((ctx.garden_root / "hosts" / "ttycast" / "host.toml").is_file())
            self.assertFalse((ctx.garden_root / "profiles" / "hosts" / "ttycast").exists())

            # 2. Wish identity flags (--username/--timezone/--ssh-key) route to non-interactive wish cast (unified & --classic)
            with (
                mock.patch.object(sys, "stdin", tty_in),
                mock.patch.object(sys, "stdout", _TtyBuf()),
                mock.patch.object(wish, "run_wish_tui") as m_tui_skip,
            ):
                wish.cmd_seed_host(ctx, cli.parse_cli_args(parser, [
                    "seed", "host", "idbox", "--portable", "--timezone", "Asia/Tokyo",
                    "--username", "alice", "--sudo", "wheel", "--ssh-key", "github:locez", "--ssh-port", "2222",
                ]))
            m_tui_skip.assert_not_called()
            id_data = tomllib.loads((ctx.garden_root / "hosts" / "idbox" / "host.toml").read_text(encoding="utf-8"))
            self.assertEqual(id_data["system"]["timezone"], "Asia/Tokyo")
            self.assertEqual(id_data["users"]["alice"]["ssh_keys"], ["github:locez"])
            self.assertEqual(id_data["network"]["ssh_port"], 2222)
            self.assertFalse((ctx.garden_root / "profiles" / "hosts" / "idbox").exists())

            with (
                mock.patch.object(sys, "stdin", notty_in),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                wish.cmd_seed_host(ctx, cli.parse_cli_args(parser, [
                    "seed", "host", "idclassic", "--portable", "--classic", "--username", "alice", "--timezone", "UTC",
                ]))
            self.assertTrue((ctx.garden_root / "profiles" / "hosts" / "idclassic" / "parent").is_file())
            self.assertFalse(grimoire.is_unified_host(ctx.garden_root / "hosts" / "idclassic"))

            # 3. Non-TTY without --preset routes to init_host (default preset=server, unified=True)
            with (
                mock.patch.object(sys, "stdin", notty_in),
                mock.patch.object(wish, "run_wish_tui") as m_tui_ci,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                wish.cmd_seed_host(ctx, cli.parse_cli_args(parser, ["seed", "host", "cibox", "--portable"]))
            m_tui_ci.assert_not_called()
            self.assertTrue(grimoire.is_unified_host(ctx.garden_root / "hosts" / "cibox"))

            # 4. Combining wish identity flags with init-only flags (--from/--mixins/--no-binpkg/--v3) exits 1 cleanly
            for bad_argv in (
                ["seed", "host", "bad1", "--username", "alice", "--from", "cibox", "--portable"],
                ["seed", "host", "bad2", "--timezone", "UTC", "--mixins", "base", "--portable"],
                ["seed", "host", "bad3", "--ssh-key", "github:locez", "--no-binpkg", "--portable"],
            ):
                err = io.StringIO()
                with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm_c:
                    wish.cmd_seed_host(ctx, cli.parse_cli_args(parser, bad_argv))
                self.assertEqual(cm_c.exception.code, 1)
                self.assertIn("cannot combine", err.getvalue())
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])


class TestWishWizardTuiHeadless(unittest.TestCase):
    def test_full_4_step_headless_navigation_edit_preview_and_cast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _make_wish_garden(Path(tmp), split=True)
            with mock.patch.object(hardware, "probe_hardware", return_value=DEFAULT_AMD64_VM_HW):
                d = wish.WishDraft.create(ctx, host_name="oldname", preset="server", arch="amd64", portable=False, detect_env=False)
                d.hw = DEFAULT_AMD64_VM_HW
            win = MockWin(rows=30, cols=100)
            app = wish.WishWizardApp(win, ctx, d)
            app.draw()
            screen0 = win.text()
            self.assertIn("LocezOS Wish · Step 1/4 · Resonance", screen0)
            self.assertIn("AuthenticAMD 4T", screen0)
            self.assertFalse(win.lines[win.rows - 1][0][1].endswith("…"))

            # Step 0: edit host_name inline (reject invalid 'common', then set 'nebula'), cycle mirror, toggle portable
            _feed(app, ["\n", "\x15", *"common", "\n"])
            self.assertEqual(d.host_name, "oldname")
            self.assertIsNotNone(app.editing_key)
            self.assertIn("✖", app.status_msg)
            _feed(app, ["\x15", *"nebula", "\n"])
            self.assertEqual(d.host_name, "nebula")
            self.assertIsNone(app.editing_key)
            # Move down to portable (row 2) and mirror (row 3)
            _feed(app, ["j", "j", " ", "j", " "])
            self.assertTrue(d.portable)
            self.assertEqual(d.mirror, "ustc")

            # Step 1: advance via Tab, select 'workstation' preset, toggle 'zram' petal
            _feed(app, ["\t"])
            self.assertEqual(app.step, 1)
            self.assertIn("Step 2/4 · Petals", win.text())
            rows1 = app._step_rows()
            ws_idx = next(i for i, r in enumerate(rows1) if r[0] == "preset:workstation")
            zram_idx = next(i for i, r in enumerate(rows1) if r[0] == "mixin:zram")
            _feed(app, ["j"] * ws_idx + [" "])
            self.assertEqual(d.preset, "workstation")
            _feed(app, ["j"] * (zram_idx - ws_idx) + [" "])
            self.assertIn("zram", d.selected_mixins())

            # Step 2: advance via KEY_RIGHT, edit timezone, username, cycle shell & sudo, set github key & ssh port & with_overlays
            _feed(app, [curses.KEY_RIGHT])
            self.assertEqual(app.step, 2)
            # row 0: timezone -> Asia/Tokyo
            _feed(app, ["\n", "\x15", *"Asia/Tokyo", "\n"])
            self.assertEqual(d.timezone, "Asia/Tokyo")
            # row 3: username -> alice
            _feed(app, ["j", "j", "j", "\n", *"alice", "\n"])
            self.assertEqual(d.username, "alice")
            # row 4: user_shell cycle -> /bin/bash; row 5: sudo_mode cycle -> nopasswd
            _feed(app, ["j", " ", "j", " "])
            self.assertEqual(d.user_shell, "/bin/bash")
            self.assertEqual(d.sudo_mode, "nopasswd")
            # row 6: ssh_pubkey -> github:locez; row 7: ssh_port -> 2222; row 8: with_overlays -> True
            _feed(app, ["j", "\n", *"github:locez", "\n", "j", "\n", "\x15", *"2222", "\n", "j", " "])
            self.assertEqual(d.ssh_pubkey, "github:locez")
            self.assertEqual(d.ssh_port, 2222)
            self.assertTrue(d.with_overlays)

            # Step 3: Preview & Cast (unified single-file host.toml preview + scroll to inspect all sections!)
            _feed(app, ["\t"])
            self.assertEqual(app.step, 3)
            prev_top = win.text()
            self.assertIn("Step 4/4 · Starlight", prev_top)
            self.assertIn("• hosts/nebula/host.toml", prev_top)
            self.assertIn("[host]", prev_top)
            self.assertIn("[hardware]", prev_top)
            self.assertIn("[system]", prev_top)
            _feed(app, ["j"] * 20)
            prev_bot = win.text()
            self.assertIn('kernel = "uki"', prev_bot)
            self.assertIn("[users.alice]", prev_bot)
            self.assertIn("[network]", prev_bot)
            self.assertIn("ssh_port = 2222", prev_bot)
            self.assertIn("[storage]", prev_bot)
            _feed(app, ["k", "k"])
            self.assertEqual(app.step_key("c"), "cast")

            # Apply the wizard's draft and verify pure single-file unified host passes all checks
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                toml_path = wish.apply_wish(ctx, d)
            self.assertEqual(list((ctx.garden_root / "hosts" / "nebula").rglob("*")), [toml_path])
            self.assertFalse((ctx.garden_root / "profiles" / "hosts" / "nebula").exists())
            parsed = tomllib.loads(toml_path.read_text(encoding="utf-8"))
            self.assertEqual(parsed["host"]["arch"], "amd64")
            self.assertEqual(parsed["system"]["hostname"], "nebula")
            self.assertEqual(parsed["users"]["alice"]["shell"], "/bin/bash")
            self.assertEqual(parsed["users"]["alice"]["sudo"], "nopasswd")
            self.assertEqual(grimoire.lint_unified_manifest(parsed, all_mixins=set(d.available_mixins), reserved_repos=ctx.reserved_repos), [])
            self.assertEqual(realm.lint_host_realm(parsed), [])
            grimoire.compile_host_manifest(ctx, "nebula", parsed)
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

    def test_tui_cancel_blocks_invalid_cast_and_narrow_cjk_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _make_wish_garden(Path(tmp), split=True)
            d = wish.WishDraft.create(ctx, host_name="safe", preset="workstation", arch="amd64", portable=True, detect_env=False)

            # Cancel via 'q' and Esc touches ZERO disk files
            win = MockWin(rows=24, cols=80, keys=[curses.KEY_RESIZE, "2", "h", "q"])
            app = wish.WishWizardApp(win, ctx, d)
            self.assertEqual(app.run(), "cancel")
            self.assertFalse((ctx.garden_root / "hosts" / "safe").exists())

            # Empty mixins blocks cast on Step 4
            d.mixins.clear()
            app2 = wish.WishWizardApp(MockWin(24, 80), ctx, d)
            app2.step_key("4")
            app2.draw()
            self.assertIsNone(app2.step_key("c"))
            self.assertIn("✖ Fix before casting", app2.status_msg)
            self.assertEqual(app2.step_key("\x1b"), "cancel")

            # Tiny terminal shows resize notice without crashing; narrow 44x12 with CJK never overflows!
            tiny = MockWin(rows=6, cols=30)
            wish.WishWizardApp(tiny, ctx, d).draw()
            self.assertIn("Terminal too small", tiny.text())

            d.set_preset("workstation")
            narrow = MockWin(rows=12, cols=44)
            app_cjk = wish.WishWizardApp(narrow, ctx, d)
            app_cjk.status_msg = "花语配方星象预览很长的中文状态提示测试边界宽度裁剪"
            for step_key in ("1", "2", "3", "4"):
                app_cjk.step_key(step_key)
                app_cjk.draw()
            self.assertGreaterEqual(narrow.refreshes, 4)


if __name__ == "__main__":
    unittest.main()
