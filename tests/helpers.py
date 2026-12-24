"""Shared fixtures for LocezOS stdlib unit tests (Rule of Two)."""

from __future__ import annotations

from pathlib import Path

from locezos import config, hardware
from locezos.context import Context

DEFAULT_AMD64_VM_HW = hardware.HardwareProfile(
    arch="amd64",
    cpu_threads=4,
    cpu_vendor="AuthenticAMD",
    cpu_flags_line='CPU_FLAGS_X86="aes avx2"',
    x86_64_v3=True,
    ram_gib=16.0,
    is_vm=True,
    is_container=False,
    gpu_vendors=(),
    video_cards=(),
    has_battery=False,
    has_bluetooth=False,
    has_wifi=False,
    is_efi=True,
)


def make_temp_repo(root: Path, *, repo_name: str = "locezos", with_mixins: bool = True) -> Path:
    if with_mixins:
        for name in (
            "binpkg", "boot-uki", "base", "zram", "tools", "hardening", "tsshd", "mortis",
            "containers", "distrobox", "tailscale", "desktop-plasma",
            "desktop-niri", "desktop-hyprland", "flatpak", "dev", "media", "gaming",
        ):
            (root / "profiles" / "mixins" / name).mkdir(parents=True, exist_ok=True)
        (root / "profiles" / "mixins" / "hardening" / "services").write_text(
            "nftables-load.service\nfail2ban.service\n",
            encoding="utf-8",
        )
        h_etc = root / "profiles" / "mixins" / "hardening" / "etc"
        (h_etc / "ssh" / "sshd_config.d").mkdir(parents=True, exist_ok=True)
        (h_etc / "ssh" / "sshd_config.d" / "90-locezos-hardening.conf.tmpl").write_text(
            "# Hardening$sshd_port_line\nPasswordAuthentication no\n",
            encoding="utf-8",
        )
        (h_etc / "fail2ban" / "jail.d").mkdir(parents=True, exist_ok=True)
        (h_etc / "fail2ban" / "jail.d" / "10-sshd.local.tmpl").write_text(
            "[sshd]\nport = $ssh_port\n",
            encoding="utf-8",
        )
        (h_etc / "nftables.conf.tmpl").write_text(
            "tcp dport { $tcp_ports } accept$udp_block\n"
            "hook forward priority filter; policy $fwd_policy;$fwd_note\n",
            encoding="utf-8",
        )
        (root / "profiles" / "mixins" / "desktop-plasma" / "services").write_text(
            "NetworkManager.service\nsddm.service\n",
            encoding="utf-8",
        )
        (root / "profiles" / "mixins.toml").write_text(
            '[binpkg]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Binpkgs"\n\n'
            '[boot-uki]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Boot UKI"\n\n'
            '[base]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Base"\n\n'
            '[zram]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "ZRAM"\n\n'
            '[tools]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Tools"\n\n'
            '[hardening]\ntier = "core"\narches = ["amd64", "arm64"]\nservices = ["nftables-load.service", "fail2ban.service"]\nsummary = "Hardening"\n\n'
            '[tsshd]\ntier = "extra"\narches = ["amd64", "arm64"]\noverlays = ["locez"]\nopen_udp = ["61001-61999"]\nsummary = "tsshd"\n\n'
            '[mortis]\ntier = "extra"\narches = ["amd64", "arm64"]\nproviders = ["portage"]\noverlays = ["locez"]\nsummary = "Fast Rust Portage frontend (mortis-bin)"\n\n'
            '[containers]\ntier = "core"\narches = ["amd64", "arm64"]\nforward_policy = "accept"\nsummary = "Containers"\n\n'
            '[distrobox]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Distrobox"\n\n'
            '[tailscale]\ntier = "core"\narches = ["amd64", "arm64"]\nservices = ["tailscaled.service"]\nopen_udp = [41641]\nsummary = "Tailscale"\n\n'
            '[dev]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Dev"\n\n'
            '[desktop-plasma]\ntier = "desktop"\narches = ["amd64", "arm64"]\nservices = ["NetworkManager.service", "sddm.service"]\nsummary = "Plasma"\n\n'
            '[media]\ntier = "desktop"\narches = ["amd64", "arm64"]\nsummary = "Media"\n\n'
            '[flatpak]\ntier = "desktop"\narches = ["amd64", "arm64"]\nservices = ["locezos-flathub-setup.service"]\nsummary = "Flatpak"\n\n'
            '[desktop-niri]\ntier = "extra"\narches = ["amd64", "arm64"]\noverlays = ["guru"]\nservices = ["NetworkManager.service", "greetd.service"]\nsummary = "Niri"\n\n'
            '[desktop-hyprland]\ntier = "extra"\narches = ["amd64"]\noverlays = ["hyproverlay"]\nservices = ["NetworkManager.service", "greetd.service"]\nsummary = "Hyprland"\n\n'
            '[gaming]\ntier = "extra"\narches = ["amd64"]\noverlays = ["steam-overlay", "locez"]\nsummary = "Gaming"\n',
            encoding="utf-8",
        )
        (root / "profiles" / "hardware.toml").write_text(
            (config.REPO_ROOT / "profiles" / "hardware.toml").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        (root / "profiles" / "presets.toml").write_text(
            (config.REPO_ROOT / "profiles" / "presets.toml").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    else:
        (root / "profiles").mkdir(parents=True, exist_ok=True)
    (root / "profiles" / "repo_name").write_text(f"{repo_name}\n", encoding="utf-8")
    (root / "profiles" / "profiles.desc").write_text("# arch profile status\n", encoding="utf-8")
    (root / "hosts" / "common" / "etc").mkdir(parents=True, exist_ok=True)
    return root


def make_host_ctx(base: Path, host: str = "mybox", *, arch: str = "amd64", split: bool = False) -> Context:
    fw = make_temp_repo(base / "locezos")
    (fw / "profiles" / "mixins" / "tools" / "packages").write_text(
        "app-misc/mc\nnet-misc/telnet-bsd\n",
        encoding="utf-8",
    )
    (fw / "profiles" / "mixins" / "gaming" / "packages").write_text(
        "app-i18n/librime\napp-i18n/librime-lua\ngames-action/minecraft-launcher\ngui-wm/gamescope\n",
        encoding="utf-8",
    )
    (fw / "profiles" / "mixins" / "gaming" / "package.use").write_text(
        "games-action/minecraft-launcher bwrap\ngui-wm/gamescope pipewire\n",
        encoding="utf-8",
    )
    (fw / "profiles" / "mixins" / "gaming" / "package.accept_keywords").write_text(
        "# Gaming unstable\n"
        "app-i18n/librime ~amd64\n"
        "app-i18n/librime-lua ~amd64\n"
        ">=gui-wm/gamescope-3.17 ~amd64\n"
        "gui-wm/gamescope ~amd64\n",
        encoding="utf-8",
    )
    garden = make_temp_repo(base / "my-blooms", repo_name="my-blooms", with_mixins=False) if split else fw
    ctx = Context(fw, garden)
    prof_dir = garden / "profiles" / "hosts" / host
    host_dir = garden / "hosts" / host
    prof_dir.mkdir(parents=True, exist_ok=True)
    host_dir.mkdir(parents=True, exist_ok=True)
    prefix = "locezos:mixins/" if split else "../../mixins/"
    (prof_dir / "parent").write_text(
        f"gentoo:default/linux/{arch}/23.0/systemd\n{prefix}base\n{prefix}tools\n",
        encoding="utf-8",
    )
    (garden / "profiles" / "profiles.desc").write_text(f"{arch} hosts/{host} stable\n", encoding="utf-8")
    return ctx
