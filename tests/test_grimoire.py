"""Hermetic unit, compilation, security, distill round-trip & unified bloom tests for grimoire."""

from __future__ import annotations

import argparse
import ast
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from locezos import cli, config, grimoire, layers, portage, system
from locezos.context import Context

from helpers import make_host_ctx, make_temp_repo


def _make_pure_unified_ctx(
    base: Path,
    host: str = "starlight",
    toml_text: str | None = None,
    *,
    split: bool = True,
) -> tuple[Context, Path]:
    fw = make_temp_repo(base / "locezos")
    (fw / "metadata").mkdir(parents=True, exist_ok=True)
    (fw / "metadata" / "layout.conf").write_text("masters = gentoo\nprofile-formats = portage-2 profile-set\n", encoding="utf-8")
    (fw / "profiles" / "mixins" / "base" / "packages").write_text("sys-apps/base-pkg\n", encoding="utf-8")
    (fw / "profiles" / "mixins" / "tools" / "packages").write_text("app-misc/mc\nnet-misc/telnet-bsd\n", encoding="utf-8")
    (fw / "hosts" / "common" / "repos.conf").mkdir(parents=True, exist_ok=True)
    (fw / "hosts" / "common" / "repos.conf" / "locezos.conf").write_text(
        f"[locezos]\nlocation = {base / 'repos' / 'locezos'}\nauto-sync = no\n",
        encoding="utf-8",
    )
    (fw / "hosts" / "common" / "repos.conf" / "locez.conf").write_text(
        "[locez]\nlocation = /var/db/repos/locez\nsync-type = git\nsync-uri = https://github.com/locez/locez-overlay.git\nauto-sync = yes\n",
        encoding="utf-8",
    )
    if split:
        garden = make_temp_repo(base / "my-blooms", repo_name="my-blooms", with_mixins=False)
        (garden / "metadata").mkdir(parents=True, exist_ok=True)
        (garden / "metadata" / "layout.conf").write_text("masters = gentoo locezos\nprofile-formats = portage-2 profile-set\n", encoding="utf-8")
    else:
        garden = fw
    hdir = garden / "hosts" / host
    hdir.mkdir(parents=True, exist_ok=True)
    if toml_text is None:
        toml_text = (
            '[host]\narch = "amd64"\nmixins = ["binpkg", "base", "tools", "hardening"]\n\n'
            '[hardware]\ncpu_flags = ["aes", "avx2"]\nvideo_cards = ["amdgpu", "radeonsi"]\nmake_jobs = 8\n\n'
            '[portage]\nemerge_jobs = 4\nv3 = true\nbinhost = "ustc"\nmirror = "ustc"\n'
            'packages = ["app-editors/neovim", "gui-wm/niri::guru"]\n'
            'exclude = ["net-misc/telnet-bsd"]\nmask = ["app-misc/broken"]\n'
            '[portage.overlays]\nguru = "https://github.com/gentoo-mirror/guru.git"\n'
            '[portage.use]\n"media-video/mpv" = ["vaapi", "-dvd"]\n'
            '[portage.keywords]\n"*/*::locez" = "~amd64"\n'
            '[portage.make_conf]\nFEATURES = "candy parallel-fetch"\n'
            '[portage.make_defaults]\nGRUB_PLATFORMS = "efi-64"\n'
            '[portage.eselect]\npinentry = "pinentry-qt6"\n\n'
            '[services]\nenable = ["sshd", "tailscaled.service"]\ndisable = ["fail2ban"]\n'
            'user_enable = ["pipewire"]\nuser_disable = ["tracker-miner-fs-3"]\n\n'
            '[network]\nssh_port = 2222\nopen_tcp_ports = [443]\n\n'
            '[etc."sysctl.d/99-custom.conf"]\ncontent = "vm.swappiness = 10\\n"\nmode = "0644"\n'
        )
    (hdir / "host.toml").write_text(toml_text, encoding="utf-8")
    ctx = Context(
        fw,
        garden,
        portage_dst=base / "etc" / "portage",
        repo_dst=base / "repos" / "locezos",
        etc_manifest_path=base / "var" / "managed-etc.json",
    )
    return ctx, hdir


def _make_hermetic_run(ctx: Context):
    def _run(cmd: list[str], *, sudo: bool = False, check: bool = True, capture: bool = False, stdin_text: str | None = None):
        if cmd[0] == "getuto":
            (ctx.portage_dst / "gnupg").mkdir(parents=True, exist_ok=True)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        clean_cmd = [a for a in cmd if not a.startswith("--chown=")]
        if clean_cmd[0] == "ln":
            Path(clean_cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
        return subprocess.run(clean_cmd, check=check, text=True, capture_output=True, input=stdin_text)
    return _run


class TestUnifiedDetectionAndLint(unittest.TestCase):
    def test_detection_classic_vs_unified_and_list_hosts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "classicbox", split=True)
            # Classic host has only [network] in host.toml -> NOT unified
            (ctx.garden_root / "hosts" / "classicbox" / "host.toml").write_text("[network]\nssh_port = 2222\n", encoding="utf-8")
            self.assertFalse(grimoire.is_unified_host(ctx.garden_root / "hosts" / "classicbox"))

            # Pure unified host with NO profiles/hosts/<h>/ directory
            u_dir = ctx.garden_root / "hosts" / "unibox"
            u_dir.mkdir()
            (u_dir / "host.toml").write_text('[host]\narch = "amd64"\nmixins = ["base"]\n', encoding="utf-8")
            self.assertTrue(grimoire.is_unified_host(u_dir))

            # Empty non-unified host dir must not be discovered
            (ctx.garden_root / "hosts" / "emptyjunk").mkdir()
            self.assertEqual(config.list_hosts(ctx.garden_root), ["classicbox", "unibox"])

            # Invalid TOML raises ValueError on load_host_toml and returns False on is_unified_host
            bad_dir = ctx.garden_root / "hosts" / "broken"
            bad_dir.mkdir()
            (bad_dir / "host.toml").write_text("[host\narch = ", encoding="utf-8")
            self.assertFalse(grimoire.is_unified_host(bad_dir))
            with self.assertRaises(ValueError):
                grimoire.load_host_toml(bad_dir)
            self.assertEqual(grimoire.load_host_toml(base / "nonexistent"), {})

    def test_lint_valid_manifest_and_all_rejection_classes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir = _make_pure_unified_ctx(base)
            src_file = hdir / "files" / "hook.sh"
            src_file.parent.mkdir(parents=True)
            src_file.write_text("#!/bin/sh\necho $HOME\n", encoding="utf-8")
            src_file.chmod(0o755)
            data = grimoire.load_host_toml(hdir)
            data["etc"]["bin/hook.sh"] = {"source": "files/hook.sh"}
            data["etc"]["motd"] = "Welcome\n"
            self.assertEqual(
                grimoire.lint_unified_manifest(
                    data,
                    all_mixins={"binpkg", "base", "tools", "hardening"},
                    reserved_repos=ctx.reserved_repos,
                    host_dir=hdir,
                ),
                [],
            )

            # Security & schema rejections across every table
            bad = {
                "host": {"arch": "arm64", "mixins": ["base", "../evil", "base", "ghost"], "extra": 1},
                "hardware": {
                    "cpu_flags": ["aes;rm"],
                    "video_cards": ["amd$gpu"],
                    "make_jobs": True,
                },
                "portage": {
                    "base_profile": "../../etc/passwd",
                    "emerge_jobs": 0,
                    "v3": True,
                    "binhost": "invalid",
                    "mirror": "https://evil.test/x\n[injected]",
                    "packages": ["-cat/pkg", "*/*"],
                    "exclude": ["-app-misc/mc", "cat/pkg::guru"],
                    "mask": ["*/*"],
                    "overlays": {"gentoo": "https://a.test/g.git", "bad": "https://a.test/$(id)"},
                    "use": {"*/*": ["foo"], "cat/pkg:0": ["bar"], "app-misc/ok": ["VIDEO_CARDS:amdgpu"]},
                    "keywords": {"-bad/atom": "~amd64", "app-misc/mc": "bad kw\n"},
                    "make_conf": {"lowercase": "1", "OK_KEY": 'x"; rm -rf / #', "CMD": "$(whoami)", "BT": "`id`", "NL": "a\nb"},
                    "make_defaults": {"BAD_VAL": "foo\x00bar"},
                    "eselect": {"-bad": "ok", "pinentry": "bad target"},
                },
                "services": {
                    "enable": ["-sshd", "foo/bar", "nginx"],
                    "disable": ["nginx.service"],
                    "user_enable": ["pipewire"],
                    "user_disable": ["pipewire.service"],
                },
                "etc": {
                    "/abs.conf": "nope",
                    "../escape.conf": "nope",
                    "a/b\x00c": "nope",
                    ".tmpl": "nope",
                    "dup.conf": "a",
                    "dup.conf.tmpl": "b",
                    "both.conf": {"content": "x", "source": "files/hook.sh"},
                    "neither.conf": {"mode": "0644"},
                    "badmode.conf": {"content": "x", "mode": 644},
                    "badmode2.conf": {"content": "x", "mode": "0999"},
                    "missing.conf": {"source": "files/nope.conf"},
                    "trav.conf": {"source": "../outside.txt"},
                },
                "rogue_section": {},
            }
            issues = grimoire.lint_unified_manifest(bad, all_mixins={"base"}, reserved_repos=ctx.reserved_repos, host_dir=hdir)
            joined = "\n".join(f"{s}:{m}" for s, m in issues)
            for needle in (
                "unknown top-level section [rogue_section]",
                "[host] unknown key 'extra'",
                "[portage] invalid base_profile",
                "[host] invalid mixin name '../evil'",
                "[host] unknown mixin 'ghost'",
                "WARN:[host] duplicate mixin 'base'",
                "[hardware] invalid cpu_flags",
                "[hardware] invalid make_jobs True",
                "[portage] invalid emerge_jobs 0",
                "[portage] v3 = true is invalid on arm64",
                "[portage] invalid binhost",
                "[portage] invalid mirror",
                "[portage] invalid package atom '-cat/pkg'",
                "[portage] invalid exclude atom",
                "[portage.overlays] invalid or reserved overlay name 'gentoo'",
                "[portage.overlays.bad] invalid URI",
                "[portage.use] invalid atom '*/*'",
                "[portage.use] invalid atom 'cat/pkg:0'",
                "[portage.use.app-misc/ok] invalid USE flags",
                "[portage.make_conf] invalid variable name 'lowercase'",
                "[portage.make_conf.OK_KEY] unsafe",
                "[portage.make_conf.CMD] unsafe",
                "[portage.make_conf.BT] unsafe",
                "[portage.make_conf.NL] unsafe",
                "[portage.make_defaults.BAD_VAL] unsafe",
                "[services.enable] invalid systemd unit '-sshd'",
                "[services] unit 'nginx.service' listed in both enable and disable",
                "[services] unit 'pipewire.service' listed in both user_enable and user_disable",
                "[portage.eselect] invalid module '-bad'",
                "[portage.eselect.pinentry] invalid target",
                "[etc.'/abs.conf'] invalid relative /etc path",
                "[etc.'../escape.conf'] invalid relative /etc path",
                "[etc.'dup.conf.tmpl'] duplicate target /etc/dup.conf",
                "[etc.'both.conf'] cannot set both 'content' and 'source'",
                "[etc.'neither.conf'] must specify one of 'content' and 'source'",
                "[etc.'badmode.conf'] invalid octal mode 644",
                "[etc.'badmode2.conf'] invalid octal mode '0999'",
                "[etc.'missing.conf'] missing or escaping 'source'",
                "[etc.'trav.conf'] invalid relative 'source'",
            ):
                self.assertIn(needle, joined, f"Expected lint message containing {needle!r}")

            # emerge_jobs > make_jobs rejected
            ej_issues = grimoire.lint_unified_manifest({"host": {"arch": "amd64"}, "hardware": {"make_jobs": 4}, "portage": {"emerge_jobs": 8}})
            self.assertTrue(any("emerge_jobs (8) must be <= [hardware].make_jobs (4)" in m for _, m in ej_issues))

    def test_etc_source_symlink_escape_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir = _make_pure_unified_ctx(base)
            outside = base / "secret.txt"
            outside.write_text("TOPSECRET\n", encoding="utf-8")
            link = hdir / "files" / "escape.conf"
            link.parent.mkdir(parents=True)
            link.symlink_to(outside)

            data = {"host": {"arch": "amd64", "mixins": ["base"]}, "etc": {"leak.conf": {"source": "files/escape.conf"}}}
            issues = grimoire.lint_unified_manifest(data, host_dir=hdir)
            self.assertTrue(any("missing or escaping" in m for _, m in issues))
            with self.assertRaises(ValueError):
                grimoire.resolve_etc_entries(data, hdir)
            with self.assertRaises(ValueError):
                grimoire.compile_host_manifest(ctx, "starlight", data)


class TestCompilationAndSerialization(unittest.TestCase):
    def test_compile_split_garden_single_repo_overlays_and_determinism(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir = _make_pure_unified_ctx(base, split=True)
            # Add a custom garden mixin overriding/extending upstream
            (ctx.garden_root / "profiles" / "mixins" / "mycustom").mkdir(parents=True, exist_ok=True)
            data = grimoire.load_host_toml(hdir)
            data["host"]["mixins"].append("mycustom")
            data["portage"]["overlays"]["steam-overlay"] = "auto"
            data["portage"]["overlays"]["locez"] = "auto"

            # Populate synthetic repositories.xml cache for "auto" resolution
            xdg = base / "xdg_cache"
            xml_p = xdg / "eselect-repo" / "repositories.xml"
            xml_p.parent.mkdir(parents=True)
            xml_p.write_text(
                '<repositories><repo><name>steam-overlay</name><source type="git">https://github.com/anyc/steam-overlay.git</source></repo></repositories>\n',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(xdg)}):
                c1 = grimoire.compile_host_manifest(ctx, "starlight", data)
                c2 = grimoire.compile_host_manifest(ctx, "starlight", data)
            self.assertEqual(c1, c2)

            parent_txt = c1.profile_files["parent"].decode("utf-8")
            self.assertIn("# Generated by LocezOS from hosts/starlight/host.toml", parent_txt)
            self.assertIn("gentoo:default/linux/amd64/23.0/systemd", parent_txt)
            self.assertIn("locezos:mixins/base", parent_txt)
            self.assertIn("my-blooms:mixins/mycustom", parent_txt)

            pkgs_txt = c1.profile_files["packages"].decode("utf-8")
            self.assertIn("app-editors/neovim", pkgs_txt)
            self.assertIn("gui-wm/niri", pkgs_txt)
            self.assertNotIn("gui-wm/niri::guru", pkgs_txt)
            self.assertIn("-net-misc/telnet-bsd", pkgs_txt)

            md_txt = c1.profile_files["make.defaults"].decode("utf-8")
            self.assertIn('CPU_FLAGS_X86="-* aes avx2"', md_txt)
            self.assertIn('VIDEO_CARDS="-* amdgpu radeonsi"', md_txt)
            self.assertIn('GRUB_PLATFORMS="efi-64"', md_txt)
            self.assertIn("media-video/mpv -dvd vaapi", c1.profile_files["package.use"].decode("utf-8"))
            self.assertIn("app-misc/broken", c1.profile_files["package.mask"].decode("utf-8"))

            mc_txt = c1.portage_files["make.conf"].decode("utf-8")
            self.assertIn('COMMON_FLAGS="-march=x86-64-v3 -O2 -pipe"', mc_txt)
            self.assertIn('MAKEOPTS="-j8 -l8"', mc_txt)
            self.assertIn('EMERGE_DEFAULT_OPTS="--jobs 4 --load-average=8 --ask --verbose"', mc_txt)
            self.assertIn('FEATURES="candy parallel-fetch"', mc_txt)
            self.assertIn("x86-64-v3", c1.portage_files["binrepos.conf/gentoo.conf"].decode("utf-8"))
            self.assertIn("mirrors.ustc.edu.cn/gentoo.git", c1.portage_files["repos.conf/gentoo.conf"].decode("utf-8"))
            self.assertIn("https://github.com/anyc/steam-overlay.git", c1.portage_files["repos.conf/steam-overlay.conf"].decode("utf-8"))
            self.assertIn("https://github.com/locez/locez-overlay.git", c1.portage_files["repos.conf/locez.conf"].decode("utf-8"))
            kw_txt = c1.portage_files["package.accept_keywords/00-overlays"].decode("utf-8")
            self.assertIn("# Declared package keywords", kw_txt)
            self.assertIn("gui-wm/niri::guru ~amd64", kw_txt)
            self.assertIn("*/*::locez ~amd64", kw_txt)
            self.assertEqual(c1.services, [("sshd.service", False), ("tailscaled.service", False), ("fail2ban.service", True)])
            self.assertEqual(c1.user_services, [("pipewire.service", False), ("tracker-miner-fs-3.service", True)])
            self.assertEqual(c1.eselect, {"pinentry": "pinentry-qt6"})
            self.assertEqual(c1.inline_etc["sysctl.d/99-custom.conf"], (b"vm.swappiness = 10\n", 0o644))
            self.assertEqual(c1.profiles_desc_line, "amd64   hosts/starlight       exp")

            # Explicit overlay_uris takes priority for "auto", and unresolvable "auto" fails cleanly
            c_ovr = grimoire.compile_host_manifest(ctx, "starlight", data, overlay_uris={"steam-overlay": "https://mirror.example/steam.git"})
            self.assertIn("https://mirror.example/steam.git", c_ovr.portage_files["repos.conf/steam-overlay.conf"].decode("utf-8"))
            data["portage"]["overlays"]["unknown-ov"] = "auto"
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(base / "empty_cache")}), self.assertRaises(ValueError):
                grimoire.compile_host_manifest(ctx, "starlight", data)

            # Single-repo arm64 without binhost
            sr_ctx, _ = _make_pure_unified_ctx(base / "sr", host="pi", split=False, toml_text='[host]\narch = "arm64"\nmixins = ["base"]\n[hardware]\ncpu_flags = ["neon", "sha2"]\n')
            c_arm = grimoire.compile_host_manifest(sr_ctx, "pi", grimoire.load_host_toml(sr_ctx.garden_root / "hosts" / "pi"))
            self.assertIn("../../mixins/base", c_arm.profile_files["parent"].decode("utf-8"))
            self.assertIn('CPU_FLAGS_ARM="-* neon sha2"', c_arm.profile_files["make.defaults"].decode("utf-8"))
            self.assertIn('COMMON_FLAGS="-mcpu=native -O2 -pipe"', c_arm.portage_files["make.conf"].decode("utf-8"))
            self.assertNotIn("binrepos.conf/gentoo.conf", c_arm.portage_files)

    def test_dump_host_toml_lossless_roundtrip_edge_cases(self) -> None:
        sample = {
            "host": {"arch": "amd64", "mixins": ["base", "hardening"]},
            "hardware": {"cpu_flags": ["aes", "avx2"], "make_jobs": 8},
            "portage": {
                "emerge_jobs": 4,
                "v3": True,
                "packages": ["app-editors/neovim"],
                "use": {"media-video/mpv": ["vaapi", "-dvd"]},
                "keywords": {"gui-wm/niri::guru": "~amd64", "app-misc/foo": ["~amd64", "**"]},
                "make_conf": {"FEATURES": "candy"},
                "eselect": {"pinentry": "pinentry-qt6"},
            },
            "services": {"enable": ["sshd.service"]},
            "system": {"hostname": "starlight", "timezone": "Asia/Tokyo"},
            "users": {"alice": {"groups": ["wheel"], "sudo": "wheel"}},
            "network": {"ssh_port": 2222, "open_tcp_ports": [80, 443]},
            "storage": {"trim": True},
            "etc": {
                "motd": "Hello ✿\nLine 2\n",
                "sysctl.d/99-custom.conf": {"content": 'a = "quoted"\n# triple """ inside\nends with "', "mode": "0644"},
                "win.conf": {"content": "line1\r\nline2\\path\tval\n", "mode": "0600"},
                "big.conf": {"source": "etc/big.conf"},
            },
        }
        dumped = grimoire.dump_host_toml(sample)
        self.assertIn('[etc."sysctl.d/99-custom.conf"]', dumped)
        self.assertEqual(tomllib.loads(dumped), sample)
        self.assertEqual(grimoire.dump_host_toml(tomllib.loads(dumped)), dumped)

    def test_dump_host_toml_canonical_style_field_agnostic_and_recursive(self) -> None:
        items = [f"item-{i:02d}-value" for i in range(8)]
        # Field-agnostic: identical array under any two equal-length keys formats identically
        a = grimoire.dump_host_toml({"host": {"alpha_key": items}})
        b = grimoire.dump_host_toml({"host": {"omega_key": items}})
        self.assertEqual(a.replace("alpha_key", "X"), b.replace("omega_key", "X"))

        sample = {
            "host": {
                "arch": "amd64",
                "mixins": ["base", "tsshd", "tools", "gentoo-dev", "dev", "ai", "containers", "embedded", "desktop-plasma"],
            },
            "hardware": {
                "cpu_flags": [
                    "aes", "avx", "avx2", "avx512_bf16", "avx512_bitalg", "avx512_vbmi2",
                    "avx512_vnni", "avx512bw", "avx512cd", "avx512dq", "avx512f", "bmi1",
                ],
                "video_cards": ["amdgpu", "nvidia"],
            },
            "portage": {
                "packages": [
                    "app-admin/eclean-kernel",
                    "sys-apps/zram-generator",
                    "sys-fs/zfs",
                    "sys-kernel/xanmod-sources",
                    "x11-drivers/nvidia-drivers",
                ],
                "nested": [["a", "b"], ["c", "d"]],
            },
            "etc": {
                "regex.conf": {"content": "pattern = ^foo\\d+\\s+bar$\nnext = ok\n"},
            },
        }
        dumped = grimoire.dump_host_toml(sample)
        self.assertEqual(tomllib.loads(dumped), sample)
        self.assertEqual(grimoire.dump_host_toml(tomllib.loads(dumped)), dumped)
        # Short scalar arrays stay single-line; >80-col arrays expand uniformly with 2-space indent + trailing comma
        self.assertIn('video_cards = ["amdgpu", "nvidia"]', dumped)
        self.assertIn('packages = [\n  "app-admin/eclean-kernel",\n  "sys-apps/zram-generator",\n', dumped)
        self.assertIn('mixins = [\n  "base",\n  "tsshd",\n', dumped)
        self.assertIn('cpu_flags = [\n  "aes",\n  "avx",\n  "avx2",\n', dumped)
        # Nested arrays expand recursively rather than jamming onto one line
        self.assertIn('nested = [\n  ["a", "b"],\n  ["c", "d"],\n]', dumped)
        # Multiline strings containing backslashes use clean literal ''' quotes (no double-escaping)
        self.assertIn("content = '''\npattern = ^foo\\d+\\s+bar$\nnext = ok\n'''", dumped)
        # Custom TomlStyle controls width, indent, and trailing comma cleanly
        narrow = grimoire.dump_host_toml(
            {"hardware": {"video_cards": ["amdgpu", "nvidia"]}},
            style=grimoire.TomlStyle(indent=4, max_width=20, trailing_comma=False),
        )
        self.assertEqual(narrow, '[hardware]\nvideo_cards = [\n    "amdgpu",\n    "nvidia"\n]\n')
        self.assertEqual(tomllib.loads(narrow), {"hardware": {"video_cards": ["amdgpu", "nvidia"]}})


class TestSystemAndPortageUnifiedWiring(unittest.TestCase):
    def test_pure_unified_etc_inline_source_tmpl_modes_and_services(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir = _make_pure_unified_ctx(base)
            # Create source files with distinct permissions (0o755 executable, 0o440 restricted, .tmpl)
            fdir = hdir / "files"
            fdir.mkdir()
            exec_sh = fdir / "run.sh"
            exec_sh.write_text("#!/bin/sh\necho $HOME\n", encoding="utf-8")
            exec_sh.chmod(0o755)
            sec_f = fdir / "secret.conf"
            sec_f.write_text("restrict=1\n", encoding="utf-8")
            sec_f.chmod(0o440)
            tmpl_f = fdir / "banner.conf.tmpl"
            tmpl_f.write_text("host=$host port=$ssh_port\n", encoding="utf-8")
            tmpl_f.chmod(0o644)

            data = grimoire.load_host_toml(hdir)
            data["etc"]["bin/run.sh"] = {"source": "files/run.sh"}
            data["etc"]["sec.conf"] = {"source": "files/secret.conf"}
            data["etc"]["sec-override.conf"] = {"source": "files/secret.conf", "mode": "0777"}
            data["etc"]["banner.conf"] = {"source": "files/banner.conf.tmpl"}
            data["etc"]["literal.sh"] = {"content": "#!/bin/sh\necho $USER\n", "mode": "0755"}
            data["etc"]["motd.tmpl"] = {"content": "Welcome to $host ($ssh_port)\n"}
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(data), encoding="utf-8")

            spec = system.resolve_host(ctx, "starlight")
            self.assertEqual(system.active_mixin_names(spec), ["binpkg", "base", "tools", "hardening"])
            self.assertIn("hardening", [m.name for m in spec.active_mixins])
            # 2-arg resolve_mixin_chain works even when profiles/hosts/starlight/parent is absent
            chain2 = system.resolve_mixin_chain(ctx, spec.prof_dir)
            self.assertEqual(chain2, spec.active_mixins)

            etc_map, tvars = system.render_etc_map(ctx, spec)
            self.assertIsNotNone(tvars)
            # Inline literal preserves $USER and mode 0755
            self.assertEqual(system.desired_mode(etc_map[Path("literal.sh")]), 0o755)
            self.assertEqual(system.read_etc_content(ctx, spec, etc_map[Path("literal.sh")], tvars), b"#!/bin/sh\necho $USER\n")
            # Inline .tmpl renders $host & $ssh_port
            self.assertEqual(system.read_etc_content(ctx, spec, etc_map[Path("motd")], tvars), b"Welcome to starlight (2222)\n")
            # Source inherits +x (0755) and 0440; explicit mode masks & 0o755 (0777 -> 0755)
            self.assertEqual(system.desired_mode(etc_map[Path("bin/run.sh")]), 0o755)
            self.assertEqual(system.read_etc_content(ctx, spec, etc_map[Path("bin/run.sh")], tvars), b"#!/bin/sh\necho $HOME\n")
            self.assertEqual(system.desired_mode(etc_map[Path("sec.conf")]), 0o440)
            self.assertEqual(system.desired_mode(etc_map[Path("sec-override.conf")]), 0o755)
            # Source .tmpl renders cleanly
            self.assertEqual(system.read_etc_content(ctx, spec, etc_map[Path("banner.conf")], tvars), b"host=starlight port=2222\n")
            # Hardening mixin template renders ssh_port = 2222
            self.assertIn("Port 2222", system.read_etc_content(ctx, spec, etc_map[Path("ssh/sshd_config.d/90-locezos-hardening.conf")], tvars).decode("utf-8"))

            # End-to-end layers.plan_etc works on pure unified host
            etc_root = base / "live_etc"
            etc_root.mkdir()
            diffs = layers.plan_etc(ctx, spec, etc_root=etc_root)
            by_rel = {d.dst.relative_to(etc_root).as_posix(): d for d in diffs}
            self.assertEqual(by_rel["bin/run.sh"].mode, 0o755)
            self.assertEqual(by_rel["sec.conf"].mode, 0o440)
            self.assertEqual(by_rel["motd"].content, b"Welcome to starlight (2222)\n")
            self.assertEqual(by_rel["literal.sh"].content, b"#!/bin/sh\necho $USER\n")

            # Services merge mixins (hardening: nftables-load, fail2ban) + unified [services] overrides
            sys_svcs = dict(system.collect_service_entries(spec, "services"))
            self.assertEqual(sys_svcs["nftables-load.service"], False)
            self.assertEqual(sys_svcs["fail2ban.service"], True)  # overridden to disable!
            self.assertEqual(sys_svcs["sshd.service"], False)
            usr_svcs = dict(system.collect_service_entries(spec, "user-services"))
            self.assertEqual(usr_svcs["pipewire.service"], False)
            self.assertEqual(usr_svcs["tracker-miner-fs-3.service"], True)

    def test_pure_unified_portage_apply_zero_repo_clutter_and_fast_load_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir = _make_pure_unified_ctx(base, split=False)
            spec = system.resolve_host(ctx, "starlight")
            self.assertFalse((ctx.garden_root / "profiles" / "hosts" / "starlight").exists())

            # Plan detects repo + make.profile + repos.conf + make.conf + binrepos.conf + keywords + getuto
            planned = portage.plan_portage(ctx, spec)
            joined_plan = "\n".join(planned)
            self.assertIn("profile repository", joined_plan)
            self.assertIn("make.conf", joined_plan)
            self.assertIn("binrepos.conf", joined_plan)
            self.assertIn("package.accept_keywords", joined_plan)
            self.assertIn("getuto", joined_plan)
            # Planning MUST leave git repo completely untouched
            self.assertFalse((ctx.garden_root / "profiles" / "hosts" / "starlight").exists())

            # Apply portage hermetically (strip --chown=root:root and sudo for non-root test execution)
            with (
                mock.patch.object(system, "run", side_effect=_make_hermetic_run(ctx)),
                mock.patch("shutil.which", return_value="/usr/bin/getuto"),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                changed = portage.apply_portage(ctx, spec, dry_run=False)
            self.assertTrue(changed)

            # Deployed repo has compiled profile + updated profiles.desc!
            deployed_prof = ctx.repo_dst / "profiles" / "hosts" / "starlight"
            self.assertTrue((deployed_prof / "parent").is_file())
            self.assertIn("app-editors/neovim", (deployed_prof / "packages").read_text(encoding="utf-8"))
            self.assertIn("hosts/starlight", (ctx.repo_dst / "profiles" / "profiles.desc").read_text(encoding="utf-8"))
            self.assertIn('FEATURES="candy parallel-fetch"', (ctx.portage_dst / "make.conf").read_text(encoding="utf-8"))
            self.assertTrue((ctx.portage_dst / "binrepos.conf" / "gentoo.conf").is_file())
            self.assertTrue((ctx.portage_dst / "repos.conf" / "guru.conf").is_file())
            self.assertTrue((ctx.portage_dst / "package.accept_keywords" / "00-overlays").is_file())

            # User's git working copy has ZERO generated clutter!
            self.assertFalse((ctx.garden_root / "profiles" / "hosts" / "starlight").exists())
            self.assertEqual(sorted(p.name for p in hdir.iterdir()), ["host.toml"])
            self.assertNotIn("hosts/starlight", (ctx.garden_root / "profiles" / "profiles.desc").read_text(encoding="utf-8"))

            # Re-planning is 100% idempotent (zero drift)
            self.assertEqual(portage.plan_portage(ctx, spec), [])

            # _fast_load_profile works BOTH via deployed make.profile AND via undeployed unified ctx!
            vdb = base / "vdb"
            (vdb / "sys-apps" / "base-pkg-1.0").mkdir(parents=True)
            (vdb / "app-misc" / "mc-4.8.32").mkdir(parents=True)
            gentoo_fake = base / "repos" / "gentoo"
            (gentoo_fake / "profiles" / "default" / "linux" / "amd64" / "23.0" / "systemd").mkdir(parents=True)
            (ctx.portage_dst / "repos.conf" / "gentoo.conf").write_text(
                f"[gentoo]\nlocation = {gentoo_fake}\n", encoding="utf-8"
            )
            (ctx.portage_dst / "repos.conf" / "locezos.conf").write_text(
                f"[locezos]\nlocation = {ctx.repo_dst}\n", encoding="utf-8"
            )
            # Point make.profile directly to deployed profile in temp dir
            (ctx.portage_dst / "make.profile").unlink()
            (ctx.portage_dst / "make.profile").symlink_to(deployed_prof)
            res_dep = portage._fast_load_profile(ctx.portage_dst, vdb=vdb)
            self.assertIsNotNone(res_dep)
            prof_dep, miss_dep = res_dep  # type: ignore[misc]
            self.assertEqual(prof_dep, {"sys-apps/base-pkg", "app-misc/mc", "app-editors/neovim", "gui-wm/niri"})
            self.assertEqual(miss_dep, ["app-editors/neovim", "gui-wm/niri"])

            # Undeployed unified host (make.profile points to non-existent virtual path)
            (ctx.portage_dst / "make.profile").unlink()
            (ctx.portage_dst / "make.profile").symlink_to(base / "missing" / "profiles" / "hosts" / "starlight")
            res_uni = portage._fast_load_profile(ctx.portage_dst, ctx=ctx, vdb=vdb)
            self.assertIsNotNone(res_uni)
            self.assertEqual(res_uni, (prof_dep, miss_dep))

    def test_portage_unified_prunes_binrepos_and_preserves_zz_autounmask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir = _make_pure_unified_ctx(base, split=False)
            (hdir / "package.accept_keywords").mkdir(parents=True)
            (hdir / "package.accept_keywords" / "zz-autounmask").write_text("# user unmask\napp-misc/foo ~amd64\n", encoding="utf-8")
            spec = system.resolve_host(ctx, "starlight")
            hrun = _make_hermetic_run(ctx)
            with (
                mock.patch.object(system, "run", side_effect=hrun),
                mock.patch("shutil.which", return_value="/usr/bin/getuto"),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                portage.apply_portage(ctx, spec, dry_run=False)
            self.assertTrue((ctx.portage_dst / "binrepos.conf" / "gentoo.conf").is_file())
            self.assertTrue((ctx.portage_dst / "package.accept_keywords" / "00-overlays").is_file())
            self.assertTrue((ctx.portage_dst / "package.accept_keywords" / "zz-autounmask").is_file())

            # Now disable binhost & clear keywords/overlay packages -> binrepos.conf & 00-overlays pruned, zz-autounmask preserved!
            data = grimoire.load_host_toml(hdir)
            data["portage"]["binhost"] = "none"
            data["portage"]["packages"] = ["app-editors/neovim"]
            data["portage"].pop("keywords", None)
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(data), encoding="utf-8")
            with (
                mock.patch.object(system, "run", side_effect=hrun),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                portage.apply_portage(ctx, system.resolve_host(ctx, "starlight"), dry_run=False)
            self.assertFalse((ctx.portage_dst / "binrepos.conf").exists())
            self.assertFalse((ctx.portage_dst / "package.accept_keywords" / "00-overlays").exists())
            self.assertTrue((ctx.portage_dst / "package.accept_keywords" / "zz-autounmask").is_file())

    def test_resolve_mixin_chain_unified_garden_override_and_transitive_parents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx, hdir = _make_pure_unified_ctx(base, split=True, toml_text='[host]\narch = "amd64"\nmixins = ["custom"]\n')
            cmix = ctx.garden_root / "profiles" / "mixins" / "custom"
            cmix.mkdir(parents=True, exist_ok=True)
            (cmix / "parent").write_text("locezos:mixins/base\n", encoding="utf-8")
            spec = system.resolve_host(ctx, "starlight")
            self.assertEqual([p.name for p in spec.active_mixins], ["base", "custom"])
            self.assertEqual(spec.active_mixins[0], (ctx.framework_root / "profiles" / "mixins" / "base").resolve())
            self.assertEqual(spec.active_mixins[1], cmix.resolve())

    def test_grimoire_import_layer_l2_rule(self) -> None:
        src = (config.PACKAGE_ROOT / "grimoire.py").read_text(encoding="utf-8")
        tree = ast.parse(src, filename="grimoire.py")
        rel_deps: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 1:
                if node.module:
                    rel_deps.add(node.module)
                else:
                    rel_deps.update(a.name for a in node.names)
        self.assertTrue(rel_deps <= {"config", "context", "ui"}, f"grimoire.py violates L2 purity: {rel_deps}")


class TestDistillLegacyHostAndPrune(unittest.TestCase):
    def test_smart_distill_thresholds_parity_and_prune_legacy_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "legacybox", arch="amd64", split=True)
            pdir = ctx.garden_root / "profiles" / "hosts" / "legacybox"
            hdir = ctx.garden_root / "hosts" / "legacybox"
            (pdir / "parent").write_text(
                "gentoo:default/linux/amd64/23.0/desktop/plasma/systemd\nlocezos:mixins/binpkg\nlocezos:mixins/base\nlocezos:mixins/tools\n",
                encoding="utf-8",
            )
            (pdir / "make.defaults").write_text(
                'CPU_FLAGS_X86="-* aes avx2"\nVIDEO_CARDS="-* amdgpu"\nGRUB_PLATFORMS="efi-64"\n',
                encoding="utf-8",
            )
            (pdir / "packages").write_text("# Host pkgs\napp-editors/neovim\n-net-misc/telnet-bsd\n", encoding="utf-8")
            (pdir / "package.use").write_text("media-video/mpv vaapi -dvd\n", encoding="utf-8")
            (pdir / "package.mask").write_text("app-misc/broken\n", encoding="utf-8")
            (hdir / "make.conf").write_text(
                'COMMON_FLAGS="-march=x86-64-v3 -O2 -pipe"\nCFLAGS="${COMMON_FLAGS}"\nCXXFLAGS="${COMMON_FLAGS}"\n'
                'FCFLAGS="${COMMON_FLAGS}"\nFFLAGS="${COMMON_FLAGS}"\nMAKEOPTS="-j8 -l8"\n'
                'EMERGE_DEFAULT_OPTS="--jobs 4 --load-average=8 --ask --verbose"\nACCEPT_LICENSE="*"\n'
                'GENTOO_MIRRORS="https://mirrors.ustc.edu.cn/gentoo https://mirrors.tuna.tsinghua.edu.cn/gentoo https://distfiles.gentoo.org"\n'
                'LC_MESSAGES="C.utf8"\nFEATURES="candy"\n',
                encoding="utf-8",
            )
            (hdir / "binrepos.conf").mkdir()
            (hdir / "binrepos.conf" / "gentoobinhost.conf").write_text(
                "[gentoobinhost]\npriority = 1\nsync-uri = https://mirrors.ustc.edu.cn/gentoo/releases/amd64/binpackages/23.0/x86-64-v3\n",
                encoding="utf-8",
            )
            (hdir / "repos.conf").mkdir()
            (hdir / "repos.conf" / "guru.conf").write_text(
                "[guru]\nlocation = /var/db/repos/guru\nsync-type = git\nsync-uri = https://github.com/gentoo-mirror/guru.git\nauto-sync = yes\n",
                encoding="utf-8",
            )
            (hdir / "package.accept_keywords").mkdir()
            (hdir / "package.accept_keywords" / "00-overlays").write_text("# guru\ngui-wm/niri::guru ~amd64\n", encoding="utf-8")
            (hdir / "package.accept_keywords" / "zz-autounmask").write_text("# inbox\n", encoding="utf-8")
            (hdir / "services").write_text("sshd.service\n-bluetooth.service\n", encoding="utf-8")
            (hdir / "user-services").write_text("pipewire.service\n", encoding="utf-8")
            (hdir / "eselect").write_text("pinentry pinentry-qt6\n", encoding="utf-8")
            (hdir / "host.toml").write_text(
                '[system]\nhostname = "legacybox"\ntimezone = "UTC"\n\n[network]\nssh_port = 2222\n',
                encoding="utf-8",
            )
            # Protected host assets
            (hdir / "veil.pub").write_text("age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p\n", encoding="utf-8")
            (hdir / "secrets").mkdir()
            (hdir / "secrets" / "tok.age").write_bytes(b"age-encryption.org/v1\nbody\n")
            (hdir / "kernel").mkdir()
            (hdir / "kernel" / "config").write_text("CONFIG_FOO=y\n", encoding="utf-8")

            # Mix of small inlineable & large/binary etc files
            ed = hdir / "etc"
            (ed / "sysctl.d").mkdir(parents=True)
            (ed / "sysctl.d" / "99-small.conf").write_text("vm.swappiness = 10\n", encoding="utf-8")
            small_sh = ed / "small.sh"
            small_sh.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
            small_sh.chmod(0o755)
            (ed / "long-lines.conf").write_text("\n".join(f"line_{i}=1" for i in range(20)) + "\n", encoding="utf-8")
            (ed / "long-bytes.conf").write_text("x" * 1200 + "\n", encoding="utf-8")
            (ed / "logo.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02")

            # Distill & verify smart thresholding
            distilled = grimoire.distill_legacy_host(ctx, "legacybox")
            self.assertEqual(grimoire.lint_unified_manifest(distilled, host_dir=hdir), [])
            self.assertEqual(distilled["portage"]["base_profile"], "gentoo:default/linux/amd64/23.0/desktop/plasma/systemd")
            self.assertEqual(distilled["hardware"]["cpu_flags"], ["aes", "avx2"])
            self.assertEqual(distilled["hardware"]["video_cards"], ["amdgpu"])
            self.assertEqual(distilled["portage"]["binhost"], "ustc")
            self.assertTrue(distilled["portage"]["v3"])
            self.assertEqual(distilled["hardware"]["make_jobs"], 8)
            self.assertEqual(distilled["portage"]["emerge_jobs"], 4)
            self.assertEqual(distilled["portage"]["make_conf"], {"FEATURES": "candy"})
            self.assertEqual(distilled["system"]["hostname"], "legacybox")
            self.assertEqual(distilled["network"]["ssh_port"], 2222)

            # Threshold checks: small files inlined (preserving mode), large & binary files referenced via source!
            self.assertEqual(distilled["etc"]["sysctl.d/99-small.conf"], {"content": "vm.swappiness = 10\n"})
            self.assertEqual(distilled["etc"]["small.sh"], {"content": "#!/bin/sh\necho ok\n", "mode": "0755"})
            self.assertEqual(distilled["etc"]["long-lines.conf"], {"source": "etc/long-lines.conf"})
            self.assertEqual(distilled["etc"]["long-bytes.conf"], {"source": "etc/long-bytes.conf"})
            self.assertEqual(distilled["etc"]["logo.bin"], {"source": "etc/logo.bin"})

            # `garden migrate --dry-run --json --show-compiled` does NOT modify files
            parser = cli.build_parser()
            jbuf = io.StringIO()
            with contextlib.redirect_stdout(jbuf):
                grimoire.cmd_distill(
                    ctx,
                    cli.parse_cli_args(parser, ["--host", "legacybox", "garden", "migrate", "--dry-run", "--show-compiled", "--json"]),
                )
            jrep = json.loads(jbuf.getvalue())
            self.assertTrue(jrep["dry_run"])
            self.assertEqual(jrep["inlined_etc"], ["small.sh", "sysctl.d/99-small.conf"])
            self.assertEqual(jrep["sourced_etc"], ["logo.bin", "long-bytes.conf", "long-lines.conf"])
            self.assertTrue(pdir.is_dir())

            # --prune-legacy refused if --out points elsewhere
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                grimoire.cmd_distill(
                    ctx,
                    argparse.Namespace(host="legacybox", dry_run=False, show_compiled=False, prune_legacy=True, json=False, out=str(base / "other.toml")),
                )
            self.assertEqual(cm.exception.code, 1)

            # Execute real distill + --prune-legacy
            with contextlib.redirect_stdout(io.StringIO()):
                grimoire.cmd_distill(
                    ctx,
                    argparse.Namespace(host="legacybox", dry_run=False, show_compiled=True, prune_legacy=True, json=False, out=None),
                )

            # Legacy profile & superseded host files pruned
            self.assertFalse(pdir.exists())
            self.assertFalse((hdir / "make.conf").exists())
            self.assertFalse((hdir / "services").exists())
            self.assertFalse((hdir / "eselect").exists())
            self.assertFalse((hdir / "binrepos.conf").exists())
            self.assertFalse((hdir / "repos.conf").exists())
            self.assertFalse((hdir / "package.accept_keywords" / "00-overlays").exists())
            self.assertFalse((ed / "sysctl.d" / "99-small.conf").exists())
            self.assertFalse((ed / "small.sh").exists())

            # Protected assets AND source-referenced files MUST STILL EXIST!
            self.assertTrue((hdir / "host.toml").is_file())
            self.assertTrue((hdir / "veil.pub").is_file())
            self.assertTrue((hdir / "secrets" / "tok.age").is_file())
            self.assertTrue((hdir / "kernel" / "config").is_file())
            self.assertTrue((hdir / "package.accept_keywords" / "zz-autounmask").is_file())
            self.assertTrue((ed / "long-lines.conf").is_file())
            self.assertTrue((ed / "long-bytes.conf").is_file())
            self.assertTrue((ed / "logo.bin").is_file())

            # Post-prune pure unified host resolves, collects all 5 /etc entries & services cleanly!
            self.assertTrue(grimoire.is_unified_host(hdir))
            spec = system.resolve_host(ctx, "legacybox")
            emap = system.collect_etc_map(spec)
            for k in ("sysctl.d/99-small.conf", "small.sh", "long-lines.conf", "long-bytes.conf", "logo.bin"):
                self.assertIn(Path(k), emap)
            self.assertEqual(system.desired_mode(emap[Path("small.sh")]), 0o755)
            self.assertEqual(system.read_etc_content(ctx, spec, emap[Path("logo.bin")]), b"\x89PNG\r\n\x1a\n\x00\x01\x02")
            self.assertEqual(dict(system.collect_service_entries(spec, "services"))["bluetooth.service"], True)

            # Distilling an already-unified pure host is idempotent!
            self.assertEqual(grimoire.distill_legacy_host(ctx, "legacybox"), distilled)

            # Distilling arm64 CPU_FLAGS_ARM="-* neon sha2" also lifts into [hardware].cpu_flags cleanly
            arm_ctx = make_host_ctx(base / "arm", "pibox", arch="arm64", split=True)
            arm_pdir = arm_ctx.garden_root / "profiles" / "hosts" / "pibox"
            (arm_pdir / "make.defaults").write_text('CPU_FLAGS_ARM="-* neon sha2"\n', encoding="utf-8")
            arm_distilled = grimoire.distill_legacy_host(arm_ctx, "pibox")
            self.assertEqual(arm_distilled["hardware"]["cpu_flags"], ["neon", "sha2"])
            arm_compiled = grimoire.compile_host_manifest(arm_ctx, "pibox", arm_distilled)
            self.assertIn('CPU_FLAGS_ARM="-* neon sha2"', arm_compiled.profile_files["make.defaults"].decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
