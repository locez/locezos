<div align="center">

# ✿ LocezOS ✦

**Declarative Gentoo OS · Single-File `host.toml` · Native Portage Mixins · Reversible Git Convergence**

![Gentoo](https://img.shields.io/badge/Gentoo-Native%20Portage-ff9ec7?style=flat-square&logo=gentoo&logoColor=white)
![Arch](https://img.shields.io/badge/Arch-x86__64%20%7C%20aarch64-c8a2ff?style=flat-square)
![Python](https://img.shields.io/badge/CLI-Python%203%20Stdlib-7fe5c8?style=flat-square&logo=python&logoColor=222)

*May your kernels boot clean, configs converge pure & builds stay green* 🌸

<br/>

<img src="assets/card-preview.svg" alt="LocezOS terminal card preview" width="760"/>

</div>

---

## 🌸 Why LocezOS

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>📄 Single-File <code>host.toml</code>, Pure Gentoo Underneath</strong><br/>
      Declare a complete host—mixins, hardware, Portage packages/USE/keywords/overlays/crossdev, systemd units, users, firewall, and arbitrary FHS configs—in one clean <code>hosts/&lt;host&gt;/host.toml</code>. Compiles deterministically into native Portage profiles in ephemeral staging with zero generated clutter and zero lock-in (classic multi-file hosts remain 100% supported).
    </td>
    <td width="50%" valign="top">
      <strong>♻️ True Add-and-Delete Convergence (Git = Sole Truth)</strong><br/>
      Powered by a Cordis-inspired spatiotemporal microkernel (<code>kernel.py</code>, <code>arXiv:2608.25512</code>) and unified reversible ledger (<code>/var/lib/locezos/effects.json</code>). Removing a mixin, overlay, sudo rule, config file, service, or secret cleanly prunes it on <code>locezos bloom</code> while protecting hand edits, <code>zz-autounmask</code>, systemd vendor presets, and active remote sessions. Rollback is simply <code>git revert &amp;&amp; locezos bloom</code>.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>🪄 Composable Mixins, Binpkgs &amp; Wayland Stacks</strong><br/>
      24 upstream mixins + 6 presets out of the box: signed Gentoo <code>binpkg</code>, <code>boot-uki</code>, <code>hardening</code> (<code>nftables</code> + <code>fail2ban</code> + <code>sshd</code>), <code>tailscale</code>, <code>zram</code>, <code>distrobox</code>, <code>flatpak</code>, and Wayland desktops (<code>desktop-plasma</code>, <code>desktop-niri</code>, <code>desktop-hyprland</code>). Compose interactively with <code>locezos wish</code> or <code>locezos mix ui</code>.
    </td>
    <td width="50%" valign="top">
      <strong>🤖 AI-Native, Privacy-Guarded &amp; Shareable Gardens</strong><br/>
      Ships built-in Agent Skills (<code>skills/locezos/</code>, <code>skills/locezos-garden/</code>), single-shot <code>status context --json</code>, and pre-apply <code>doctor verify</code>. Encrypt secrets with <code>locezos veil</code> (<code>age</code> → tmpfs <code>/run/secrets/</code> <code>0400</code>), deploy bare-metal or over SSH (<code>garden deploy</code>), and share sanitized bundles (<code>garden export</code>).
    </td>
  </tr>
</table>

---

## ✨ Quickstart

```bash
# 1. Install CLI, multi-shell completions & Agent Skills (optional custom alias: NAME=myos)
git clone https://github.com/locez/locezos.git ~/locezos && cd ~/locezos
make install

# 2. Seed your own garden repo OR clone a shared one (auto-binds ~/.config/locezos/garden)
locezos seed ~/my-blooms
# locezos garden clone https://github.com/locez/locezos-blooms.git

# 3. Create a host (interactive wizard or scripted) — or migrate a classic multi-file host
locezos wish
# locezos seed host --preset workstation --binhost official --with-overlays
# locezos garden migrate --dry-run --show-compiled

# 4. Preview diffs & converge (<1s), then sync & weave @profile
locezos bloom --dry-run --diff
locezos weave --bloom --sync
```

### Example `hosts/<host>/host.toml`

```toml
[host]
arch = "amd64"
mixins = [
  "binpkg",
  "boot-uki",
  "hardening",
  "zram",
  "base",
  "tools",
  "dev",
  "desktop-niri",
  "flatpak",
  "tailscale",
]

[hardware]
cpu_flags = ["aes", "avx2", "fma3", "sse4_2"]
video_cards = ["amdgpu", "radeonsi"]
make_jobs = 16
emerge_jobs = 4
v3 = true
binhost = "official"  # official | ustc | tuna | none

[portage]
packages = ["app-misc/fastfetch", "media-video/mpv"]
exclude = ["net-misc/telnet-bsd"]
overlays = { guru = "auto", crossdev = "local" }
crossdev = ["-t aarch64-unknown-linux-gnu"]
use = { "media-video/mpv" = ["vaapi", "-dvd"] }
keywords = { "gui-wm/niri::guru" = "~amd64" }
make_defaults = { INPUT_DEVICES = "wacom" }  # incremental append (no "-*")

[services]
enable = ["docker.service"]
disable = ["bluetooth.service"]
eselect = { pinentry = "pinentry-qt6" }

[system]
hostname = "orchid"
timezone = "Asia/Tokyo"
locale = "en_US.UTF-8"
keymap = "us"
kernel = "uki"  # bin | uki | custom

[users.alice]
groups = ["wheel", "video", "docker"]
shell = "/usr/bin/fish"
sudo = "wheel"  # none | wheel | nopasswd (visudo-checked 0440)
ssh_keys = ["github:alice"]

[network]
ssh_port = 2222
open_tcp_ports = [80, 443]  # tailscale mixin auto-opens UDP 41641

[storage]
trim = true  # filesystem-agnostic (ZFS / ext4 / XFS / Btrfs)

# Unified FHS projection: inline `content` (<=16L) or host-relative `source` (.tmpl & mode supported)
[etc."sysctl.d/99-workstation.conf"]
content = """
vm.swappiness = 10
fs.inotify.max_user_watches = 524288
"""

[etc."portage/env/no-lto.conf"]  # arbitrary /etc/portage/* drop-ins, collision-checked & GC'd
content = """
CFLAGS="${CFLAGS} -fno-lto"
CXXFLAGS="${CXXFLAGS} -fno-lto"
"""

[etc."nftables.d/custom.nft"]
source = "files/custom.nft"
mode = "0644"

[files."/boot/loader/loader.conf"]  # safe FHS allowlist roots: /etc, /boot/loader, /usr/local
content = """
timeout 3
console-mode max
"""
```

### Everyday Operations

```bash
# Compose mixins, packages, USE, services & overlays (-a applies immediately)
locezos mix ui                                  # Full-screen transactional TUI studio
locezos mix add tailscale distrobox -a          # Add mixins
locezos mix pick gaming gamescope -a            # Cherry-pick a package + its USE/keywords
locezos mix use media-video/mpv vaapi -dvd -a   # Per-package USE flags
locezos mix adopt --all -a                      # Promote ad-hoc @world trials into host.toml

# Secrets (age -> tmpfs /run/secrets/ 0400), Bootstrap, Deploy & Share
locezos veil init && locezos veil seal tailscale_authkey ./key.txt
sh src/locezos/scripts/bootstrap.sh --preset workstation --host orchid --dry-run
locezos garden deploy root@my-server.example.com --preset server --dry-run
locezos garden export ./orchid.tar.gz --single-file
```

---

## 📖 Commands (12 Poetic Top-Level Verbs)

| Group | Command | Purpose |
| :--- | :--- | :--- |
| **Create & Compose** | `seed [dir \| host]` | Seed a personal garden repo or scaffold/clone a host (`host.toml`) |
| | `wish [host]` | 4-step interactive curses wizard for new hosts |
| | `mix [ui\|list\|add\|rm\|pick\|use\|service\|overlay\|adopt]` | Declaratively compose mixins, packages, USE, services & overlays |
| **Apply & Maintain** | `bloom [layer] [--dry-run] [--diff] [--weave]` | Reconcile all layers (`<1s`) with reversible add-and-delete GC |
| | `weave [profile\|world\|crossdev] [--sync] [--bloom]` | Sync & emerge `@profile`, `@world`, or declared `crossdev` targets |
| | `prune [--dry-run]` | Deselect redundant `@world` entries & depclean |
| | `gather [all\|portage\|kernel]` | Gather `zz-autounmask` & kernel `.config` back into Git |
| **Inspect & Diagnose** | `card [--json]` | Unified host card (petals, badges & share snippet) |
| | `status [drift\|probe\|context] [--json]` | Drift snapshot, hardware probe, or single-shot AI JSON context |
| | `doctor [check\|lint\|verify] [--strict] [--json]` | System health check, strict schema/privacy lint, or pre-apply gate |
| **Secrets & Fleet** | `veil [status\|init\|seal\|reveal]` | Manage `age`-encrypted repo secrets in tmpfs `/run/secrets/` |
| | `garden [status\|doctor\|bloom\|update\|clone\|link\|deploy\|export\|migrate]` | Multi-host SSH fleet ops, sanitized export & classic migration |

---

## 🌿 Presets & Mixin Catalog

### Presets (`profiles/presets.toml`)

| Preset | Mixins | Target |
| :--- | :--- | :--- |
| **`server`** *(default)* | `binpkg` · `base` · `tools` · `hardening` · `tsshd` | Headless VPS & servers (binpkg, nftables, fail2ban, BBR, `tsshd`) |
| **`desktop`** | `binpkg` · `base` · `tools` · `dev` · `desktop-plasma` · `media` | KDE Plasma Wayland workstation |
| **`desktop-niri`** | `binpkg` · `boot-uki` · `base` · `tools` · `dev` · `desktop-niri` · `flatpak` · `media` | Scrollable-tiling Niri Wayland desktop (`+guru`) |
| **`desktop-hyprland`** | `binpkg` · `boot-uki` · `base` · `tools` · `dev` · `desktop-hyprland` · `flatpak` · `media` | Dynamic-tiling Hyprland Wayland desktop (`+hyproverlay`, `amd64`) |
| **`workstation`** | `binpkg` · `boot-uki` · `hardening` · `zram` · `base` · `tools` · `dev` · `containers` · `distrobox` · `flatpak` | Full developer workstation with UKI, ZRAM, containers & Flatpak |
| **`minimal`** | `binpkg` · `base` | Clean minimal canvas to compose from scratch |

### Upstream Mixins (`locezos mix list` · reference garden: [`locez/locezos-blooms`](https://github.com/locez/locezos-blooms))

| Tier | Mixin | Arches | Overlay | Summary |
| :--- | :--- | :--- | :--- | :--- |
| `core` | `binpkg` | `amd64, arm64` | `—` | Signed Gentoo binary packages (`getbinpkg` + `getuto`) |
| `core` | `boot-uki` | `amd64, arm64` | `—` | Unified Kernel Images (`systemd-boot` + `dracut` + `gentoo-kernel-bin`) |
| `core` | `hardening` | `amd64, arm64` | `—` | `nftables` firewall, `fail2ban` & pubkey-only `sshd` |
| `core` | `zram` | `amd64, arm64` | `—` | Compressed `zstd` ZRAM swap (`zram-generator` + VM `sysctl`) |
| `core` | `base` | `amd64, arm64` | `—` | OS, Portage & shell essentials (`fish`, `helix`, `tmux`, `git`, `rg`) |
| `core` | `tools` | `amd64, arm64` | `—` | CLI & net utilities (`bat`, `eza`, `btop`, `fzf`, `atuin`) |
| `core` | `gentoo-dev` | `amd64, arm64` | `—` | Gentoo ebuild & maintenance tools (`gentoolkit`, `pkgdev`, `mold`) |
| `core` | `dev` | `amd64, arm64` | `—` | Dev toolchains (`rust-bin` USE, `jdk`, `git-delta`, `gh`) |
| `core` | `containers` | `amd64, arm64` | `—` | Docker, QEMU & Kubernetes CLI (`kubectl`, `helm`) |
| `core` | `distrobox` | `amd64, arm64` | `—` | Rootless OCI dev containers (Distrobox + Podman) |
| `core` | `tailscale` | `amd64, arm64` | `—` | WireGuard mesh VPN (auto-opens UDP `41641`) |
| `core` | `embedded` | `amd64` | `—` | Mobile, serial & cross-build (`scrcpy`, `crossdev`, `distcc`) |
| `desktop` | `desktop-plasma` | `amd64, arm64` | `—` | KDE Plasma Wayland, PipeWire, fontconfig, Alacritty & Firefox |
| `desktop` | `cjk` | `amd64, arm64` | `—` | `USE="cjk"` & Noto CJK fonts (isolated from `core` for binpkg hits) |
| `desktop` | `media` | `amd64, arm64` | `—` | Media playback & downloaders (`mpv`, `yt-dlp`, `portaudio`) |
| `desktop` | `flatpak` | `amd64, arm64` | `—` | Sandboxed desktop apps via Flatpak, XDG portals & Flathub |
| `extra` | `desktop-niri` | `amd64, arm64` | `+guru` | Niri Wayland compositor, Waybar, Fuzzel, Mako & Foot |
| `extra` | `desktop-hyprland` | `amd64` | `+hyproverlay` | Hyprland Wayland compositor, Waybar, Wofi, Mako & Foot |
| `extra` | `ai` | `amd64, arm64` | `+locez` | AI CLIs & gateway (`antigravity`, `grok`, `herdr`, `magpie`) |
| `extra` | `input` | `amd64` | `+locez` | Fcitx5 + Rime + `rime-ice` with Wayland env |
| `extra` | `im` | `amd64` | `+locez` | Telegram, QQ & WeChat |
| `extra` | `streaming` | `amd64` | `+locez` | OBS, Sunshine & `bilihud` |
| `extra` | `gaming` | `amd64` | `+steam-overlay,locez` | Steam, Lutris, Gamescope, Proton & 32-bit multilib |
| `extra` | `tsshd` | `amd64, arm64` | `+locez` | Weak-network UDP roaming SSH (`trzsz-ssh`, UDP `61001-61999`) |

---

## ✦ Architecture & Safety Guarantees

- **Cordis Spatiotemporal Microkernel (`src/locezos/kernel.py`, 29 Acyclic Stdlib Modules)**: Zero third-party dependencies, `~12ms` shell completion startup, and strictly acyclic seams (`fhs`, `pkg`/`PortageProvider`, `init`/`systemd`, `firewall`/`nftables`, `realm`, `secrets`). Distro-agnostic defaults live in `hosts/common/`; Portage-specific defaults (`repos.conf/`, `dispatch-conf.conf`) stay isolated in `providers/portage/common/`.
- **Safe Reversible Convergence**: Every managed file (`[etc]`, `[files]`, `/etc/portage/*`, `sudoers.d`), block (`authorized_keys`), service, and `/run/secrets/` file converges on both additions and deletions via `/var/lib/locezos/effects.json`. Hand-edited files (`KEEP_MODIFIED`), `zz-autounmask`, unmanaged paths, `visudo -cf` checks, systemd vendor presets (`UnitFilePreset=enabled` units such as ZFS boot units are never disabled on orphan release), and remote-transport units (`sshd`/`tailscaled`/`tsshd`/`systemd-networkd`/`NetworkManager` never receive `--now`) are protected by construction.
- **Privacy, Verification & Formal Invariants**: `doctor lint --strict` / `doctor verify` enforce schema rules, owner-collision checks, safe FHS allowlist containment, privacy scanning, and `veil` ciphertext hygiene. Core properties are verified by property-based tests and formal invariants ([`docs/INVARIANTS.md`](docs/INVARIANTS.md); run `make test && make lint && make bench`).
- **Built-in Agent Skills**: `make install` links [`skills/locezos/`](skills/locezos/SKILL.md) and [`skills/locezos-garden/`](skills/locezos-garden/SKILL.md) into `~/.agents/skills` plus detected agent directories (`~/.claude`, `~/.codex`, `~/.cursor`, `~/.config/opencode`, `~/.config/merry`, `~/.gemini`).
