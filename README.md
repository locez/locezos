<div align="center">

# ✿ LocezOS ✦

**2026 Modern Declarative Gentoo OS · Single-File `host.toml` · Native Portage Mixins · Pure Git Convergence**

![Gentoo](https://img.shields.io/badge/Gentoo-Native%20Portage-ff9ec7?style=flat-square&logo=gentoo&logoColor=white)
![Arch](https://img.shields.io/badge/Arch-x86__64%20%7C%20aarch64-c8a2ff?style=flat-square)
![Python](https://img.shields.io/badge/CLI-Python%203%20Stdlib-7fe5c8?style=flat-square&logo=python&logoColor=222)

*May your kernels boot clean, configs converge pure & builds stay green* 🌸

<br/>

<img src="assets/card-preview.svg" alt="LocezOS terminal card preview" width="760"/>

</div>

---

## 🌸 What Blooms Out of the Box

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>✨ Guided Wish &amp; Cordis Reversible Convergence</strong><br/>
      Create hosts via the interactive <code>locezos wish</code> (or <code>locezos seed host</code>) wizard, preview diffs and reconcile every layer in <code>&lt;1s</code> with <code>locezos bloom</code> (with optional <code>--weave</code>). Backed by a Cordis-inspired spatiotemporal microkernel (<code>kernel.py</code>) and unified reversible <code>EffectLedger</code> (<code>/var/lib/locezos/effects.json</code>), full add-and-delete convergence automatically prunes removed Portage overlays/binhosts/keywords/raw drop-ins, <code>/etc</code>, <code>/boot/loader</code> &amp; <code>/usr/local</code> files, revoked <code>sudoers.d/90-locezos-*</code>, orphaned systemd units, <code>authorized_keys</code> blocks, and <code>/run/secrets/</code> orphans.
    </td>
    <td width="50%" valign="top">
      <strong>⚡ Fast Binpkgs &amp; Modern UKI Boot, Pure Gentoo Underneath</strong><br/>
      Signed Gentoo binary packages (<code>binpkg</code>) and Unified Kernel Images (<code>boot-uki</code>: <code>systemd-boot</code> + <code>dracut</code> + <code>gentoo-kernel-bin</code>) work on day one, falling back seamlessly to source builds whenever you tweak USE flags or kernels. 100% standard Portage—zero lock-in.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>🪄 2026 Wayland Desktops, Shell &amp; Rootless Containers</strong><br/>
      First-class <code>desktop-niri</code>, <code>desktop-hyprland</code>, and <code>desktop-plasma</code> Wayland stacks, <code>flatpak</code> (Flathub + XDG portals), <code>distrobox</code> (Podman), <code>zram</code>, plus <code>fish</code> + Sakura <code>starship</code> + <code>atuin</code> + <code>hardware.toml</code> auto-tuning—all non-intrusive under <code>/etc</code>.
    </td>
    <td width="50%" valign="top">
      <strong>🔐 Single-File <code>host.toml</code>, Veil Secrets &amp; Hardened Mesh</strong><br/>
      Declare an entire host—<code>[host]</code>, <code>[hardware]</code>, <code>[portage]</code> (incl. <code>"local"</code> overlays &amp; <code>crossdev</code>), <code>[services]</code>, <code>[system]</code>, <code>[users.&lt;name&gt;]</code>, <code>[network]</code>, <code>[storage]</code>, <code>[etc]</code> (incl. <code>[etc."portage/..."]</code>), and <code>[files."/..."]</code> (safe allowlist roots <code>/etc</code>, <code>/boot/loader</code>, <code>/usr/local</code>)—in one clean <code>hosts/&lt;host&gt;/host.toml</code> that compiles deterministically into native Portage profiles with automatic owner-collision checks (100% compatible with classic multi-file hosts). Commit <code>age</code>-encrypted secrets safely via <code>locezos veil</code> (tmpfs <code>/run/secrets/</code> <code>0400</code>) and wire <code>nftables</code> + <code>tailscale</code> + <code>sshd</code>/<code>fail2ban</code> automatically.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>🌿 Git Single Source of Truth, Unified Card &amp; Export</strong><br/>
      Your Git garden (<code>locezos-blooms</code>) is the sole source of truth: config rollback is simply <code>git revert</code> + <code>locezos bloom</code>, root filesystem rollback belongs to native ZFS/Btrfs snapshots, and <code>[storage]</code> stays filesystem-agnostic. Inspect petals, badges &amp; share snippets via <code>locezos card</code>, and export privacy-audited bundles with <code>locezos garden export &lt;dest&gt; [--single-file]</code>.
    </td>
    <td width="50%" valign="top">
      <strong>🚀 Bare-Metal Bootstrap, SSH Deploy &amp; Personal Gardens</strong><br/>
      Bootstrap bare-metal/LiveCD/Stage3 hosts via POSIX <code>scripts/bootstrap.sh</code>, wipe &amp; convert Debian/Ubuntu VPSes over SSH with <code>locezos garden deploy</code>, install under your own alias (<code>make install NAME=myos</code>), share gardens (<code>locezos garden clone</code>/<code>link</code>), and drop custom subcommands in <code>plugins/</code>.
    </td>
  </tr>
</table>

### 🎀 Data-Driven Presets (`profiles/presets.toml`)

| Preset | Mixins | Ready For |
| :--- | :--- | :--- |
| **`server`** *(default)* | `binpkg` · `base` · `tools` · `hardening` · `tsshd` | Cloud VPS & headless servers (signed binpkgs, firewall, fail2ban, BBR, bounded journald, UDP `tsshd`) |
| **`desktop`** | `binpkg` · `base` · `tools` · `dev` · `desktop-plasma` · `media` | KDE Plasma Wayland workstation (PipeWire, crisp fontconfig, dev & media) |
| **`desktop-niri`** | `binpkg` · `boot-uki` · `base` · `tools` · `dev` · `desktop-niri` · `flatpak` · `media` | Scrollable-tiling Niri Wayland desktop with UKI boot, Flatpak, dev & media (`+guru`) |
| **`desktop-hyprland`** | `binpkg` · `boot-uki` · `base` · `tools` · `dev` · `desktop-hyprland` · `flatpak` · `media` | Dynamic-tiling Hyprland Wayland desktop with UKI boot, Flatpak, dev & media (`+hyproverlay`, `amd64`) |
| **`workstation`** | `binpkg` · `boot-uki` · `hardening` · `zram` · `base` · `tools` · `dev` · `containers` · `distrobox` · `flatpak` | Modern developer workstation with UKI boot, hardening, ZRAM, Docker/Podman, Distrobox & Flatpak |
| **`minimal`** | `binpkg` · `base` | Minimal Gentoo canvas to compose your own spells from scratch (`locezos wish` / `locezos mix ui`) |

> **✨ Custom Presets & Add-ons**: define your own presets (e.g. `homelab`) in `<garden>/profiles/presets.toml`, clone an existing host with `locezos seed host --from <host>`, or layer on `tailscale`, `cjk` + `input` (Fcitx5 + Rime), `im` (Telegram / QQ / WeChat), `gaming` (Steam / Gamescope / Proton / 32-bit), `streaming` (OBS / Sunshine / bilihud), or `ai` (coding CLIs) whenever you want.

---

## ✨ Quickstart

### 1. Guided Setup (`locezos wish` / `seed host`), Migrate & Converge (`bloom` / `weave`)

```bash
git clone https://github.com/locez/locezos.git ~/locezos && cd ~/locezos
make install                       # optionally under your own alias: make install NAME=myos

# Seed a new personal garden OR clone & bind a shared one in one command
locezos seed ~/my-blooms
# locezos garden clone https://github.com/locez/locezos-blooms.git  (or: locezos garden link ~/my-blooms)

# Cast a new single-file host.toml interactively (pass --classic for legacy multi-file layout)
locezos wish
# Or script it non-interactively / clone a sibling host into a single file:
# locezos seed host --preset workstation --binhost official --with-overlays
# locezos seed host --from my-server --with-overlays

# Already have a classic multi-file host? Migrate it safely with round-trip parity verification:
# locezos garden migrate --dry-run --show-compiled
# locezos garden migrate --prune-legacy

# Preview inline config diffs & verification gate, then bloom + weave!
locezos bloom --dry-run --diff
locezos weave --bloom --sync
```

### 2. Single-File Declarative Host (`hosts/<host>/host.toml`)

Every LocezOS host can live in a **single, human-readable `hosts/<host>/host.toml`** (default for `locezos wish` and `locezos seed host`). When `[host]` is present, LocezOS deterministically compiles native Portage profiles (`parent`, `packages`, `make.defaults`, `package.use`, `package.mask`) and `/etc/portage/` into ephemeral staging at `bloom` time—leaving **zero generated clutter in Git**, while staying **100% backward-compatible** with classic multi-file `profiles/hosts/<host>/` layouts:

```toml
# hosts/orchid/host.toml — complete declarative Gentoo host in a single file
[host]
arch   = "amd64"
mixins = ["binpkg", "boot-uki", "hardening", "zram", "base", "tools", "dev", "desktop-niri", "flatpak", "tailscale"]

[hardware]
# Single source of truth: cpu_flags/video_cards/input_devices/l10n auto-compile with "-* "
cpu_flags   = ["aes", "avx2", "fma3", "sse4_2"]
video_cards = ["amdgpu", "radeonsi"]
make_jobs   = 16
emerge_jobs = 4
v3          = true
binhost     = "official"           # official | ustc | tuna | none

[portage]
packages = ["app-misc/fastfetch", "media-video/mpv"]
exclude  = ["net-misc/telnet-bsd"]
overlays = { guru = "auto", crossdev = "local" }  # "auto", Git/Rsync URI, or "local" -> /var/db/repos/<ov>
crossdev = ["-t aarch64-unknown-linux-gnu"]       # declared toolchains read by `locezos weave crossdev`
use      = { "media-video/mpv" = ["vaapi", "-dvd"] }
keywords = { "gui-wm/niri::guru" = "~amd64" }
# Incremental overrides without "-*" stay in [portage.make_defaults] (duplicating [hardware] vars warns in lint)
make_defaults = { INPUT_DEVICES = "wacom" }

[services]
enable  = ["docker.service"]
disable = ["bluetooth.service"]
eselect = { pinentry = "pinentry-qt6" }

[system]
hostname = "orchid"
timezone = "Asia/Tokyo"
locale   = "en_US.UTF-8"
keymap   = "us"
kernel   = "uki"                   # bin | uki | custom

[users.alice]
groups   = ["wheel", "video", "docker"]
shell    = "/usr/bin/fish"
sudo     = "wheel"                 # none | wheel | nopasswd (visudo-validated 0440 sudoers.d)
ssh_keys = ["github:alice"]        # literal SSH pubkeys or github:<handle>

[network]
ssh_port       = 2222
open_tcp_ports = [80, 443]

[storage]
trim = true                        # filesystem-agnostic fstrim.timer (ZFS/ext4/XFS/Btrfs friendly)

# Managed /etc & /etc/portage files — inline tiny snippets (<=16L) with `content`, larger/scripts with `source`
[etc."sysctl.d/99-workstation.conf"]
content = """
vm.swappiness = 10
fs.inotify.max_user_watches = 524288
"""

[etc."portage/env/no-lto.conf"]    # raw non-colliding /etc/portage/* (collision-checked & zz-autounmask protected)
content = """
CFLAGS="${CFLAGS} -fno-lto"
CXXFLAGS="${CXXFLAGS} -fno-lto"
"""

[etc."nftables.d/custom-rules.nft"]
source = "files/custom-rules.nft"  # relative to hosts/orchid/; inherits file mode unless overridden
mode   = "0644"

# Extra FHS roots — safe allowlist only: /etc, /boot/loader, /usr/local (.tmpl supported, reversible GC)
[files."/boot/loader/loader.conf"]
content = """
timeout 3
console-mode max
"""
```

> **✨ Migrating Classic Hosts (`locezos garden migrate`)**: run `locezos garden migrate --dry-run --show-compiled` to preview both the unified `host.toml` and its compiled Portage files. `garden migrate` smartly inlines small UTF-8 `/etc` & loose Portage snippets (`<= 16` lines and `<= 1 KiB`) with `content`, emits `source` references for larger or binary files, distills `crossdev.targets`, `"local"` overlays, and incremental `make.defaults`, verifies compilation parity before writing, and with `--prune-legacy` cleans up superseded profile/portage files while preserving `source`-referenced files, `veil.pub`, `secrets/`, `kernel/`, and `zz-autounmask`.

### 3. Bare-Metal / LiveCD Bootstrap & Remote One-Command Deploy

```bash
# Directly on a fresh Gentoo Stage3 / LiveCD (strict POSIX sh, zero bashisms):
sh src/locezos/scripts/bootstrap.sh --preset workstation --host orchid --dry-run
sh src/locezos/scripts/bootstrap.sh --garden https://github.com/<you>/my-blooms.git --host orchid

# Remote over SSH (even wipes & converts a Debian/Ubuntu VPS into Gentoo systemd!):
locezos garden deploy root@my-server.example.com --preset server --dry-run
locezos garden deploy root@my-server.example.com --preset server --binhost official
locezos garden deploy beta --dry-run      # resolves ssh, port & alias from <garden>/garden.toml
```

### 4. Veil Secrets, Git Rollback, Host Card & Shareable Exports

```bash
# Veil — age-encrypted secrets safe in public git (decrypted only into tmpfs /run/secrets/ 0400)
locezos veil init                                  # creates 0600 /etc/locezos/veil.key + hosts/<host>/veil.pub
locezos veil seal tailscale_authkey ./key.txt      # writes hosts/<host>/secrets/tailscale_authkey.age
locezos veil status                                # audit recipients, ciphertext & revealed tmpfs files
                                                   # (removing a .age file prunes its /run/secrets/ orphan on bloom)

# Git Single Source of Truth — config rollback is pure Git + bloom (FS rollback belongs to ZFS/Btrfs)
git revert <commit> && locezos bloom --dry-run --diff && locezos bloom

# Unified Host Card & Recipe Export — clean overview + sanitized sharing
locezos card                                       # unified host card (petals, badges & share snippet)
locezos garden export ./orchid-bundle.tar.gz       # privacy-audited recipe bundle (strips secrets & keys)
locezos garden export ./orchid-single.tar.gz --single-file
                                                   # migrate & export standalone sanitized host.toml + assets
```

### 5. 🪄 Customize Any Host Like Building Blocks (`locezos mix`)

Start from any preset (or `--preset minimal`) and compose freely—`locezos mix` and `mix ui` natively edit both single-file `host.toml` and classic multi-file hosts with zero manual profile editing:

```bash
locezos mix                                    # Inspect active mixins, +added/-excluded pkgs & overlays
locezos mix list [--arch amd64] [--pure]       # Browse presets, upstream & garden mixins
locezos mix ui [gaming|find|use|services|network|overlays]
                                               # Zero-dep full-screen TUI studio (draft mode, review & save/discard)
locezos mix search fastfetch --pick -a         # Fast eix search with mixin badges -> pick & weave
locezos mix add tailscale distrobox -a         # Add mixin(s) (tailscale auto-opens UDP 41641 in nftables!)
locezos mix pick gaming gamescope -a           # Cherry-pick 1 package (+ USE & keywords) & weave
locezos mix use media-video/mpv vaapi -dvd -a  # Declaratively set per-package USE flags & weave
locezos mix service enable docker -a           # Declaratively manage systemd services & bloom
locezos mix rm net-misc/telnet-bsd -a          # Remove/exclude (-cat/pkg) & prune cleanly
locezos mix adopt --all -a                     # Promote ad-hoc @world trial packages into @profile
locezos mix overlay add guru                   # Auto-resolve Gentoo overlay registry (or pass Git URI)
locezos mix add app-misc/foo::guru             # Unlock single-package keyword only (never */*::guru)
```

---

## 📖 Grimoire of Spells (12 Poetic Commands)

```bash
# ✨ Create & Compose
locezos seed [dir]                         # ✦ Seed a personal garden repo (with custom mixins & presets)
locezos seed host [name] [--preset name|--from host] [--classic] [--portable] [--with-overlays]
                                           # ✦ Scaffold or clone a host (single-file host.toml default; interactive on TTY)
locezos wish [host] [--preset name] [--classic] [--portable] [--non-interactive]
                                           # ✿ 4-step interactive curses wizard (single-file host.toml default)
locezos mix [show|ui|list|inspect|search|add|rm|pick|use|service|overlay|adopt]
                                           # ✿ Compose mixins, pkgs, USE, services & overlays (-a to apply)

# 🌸 Apply & Maintain
locezos bloom [layer] [--dry-run] [--diff] [--weave]
                                           # ✦ Reconcile layers (<1s) with full add-and-delete convergence
locezos weave [profile|world|crossdev] [--sync] [--bloom] [--dry-run]
                                           # ✦ Sync & install @profile, @world, or crossdev toolchains (--bloom first)
locezos prune [--dry-run]                  # ✦ Deselect redundant world entries & depclean
locezos gather [all|portage|kernel] [--running]
                                           # ✦ Gather autounmask & kernel .config back into Git

# ✧ Inspect & Diagnose
locezos card [--json]                      # ✿ Unified host card (petals, badges & share snippet)
locezos status [drift|probe|context] [--json]
                                           # ✧ Drift report, hardware probe (`probe`), or AI snapshot (`context`)
locezos doctor [check|lint|verify] [--strict] [--json]
                                           # ✦ System health (`check`), strict profile/privacy `lint`, or `verify` gate

# 🌿 Secrets & Fleet
locezos veil [status|init|seal|reveal]     # ✦ age-encrypted repo secrets -> tmpfs /run/secrets/ (0400)
locezos garden [status|doctor|bloom|update|clone|link|deploy|export|migrate]
                                           # ✿ Fleet ops, `update`, SSH `deploy`, sanitized `export` & `migrate`
```

---

## 🌿 Mixin Catalog (24 Upstream Mixins)

Run `locezos mix list` anytime for a live view of all 24 upstream mixins and your personal garden extensions (see live reference garden: [**`locez/locezos-blooms`**](https://github.com/locez/locezos-blooms)).

| Tier | Mixin | Arches | Extra Overlay | Summary |
| :--- | :--- | :--- | :--- | :--- |
| `core` | `binpkg` | `amd64, arm64` | `—` | Signed Gentoo binary packages (`getbinpkg` + `getuto`) |
| `core` | `boot-uki` | `amd64, arm64` | `—` | Unified Kernel Images with `systemd-boot`, `dracut` & `gentoo-kernel-bin` |
| `core` | `hardening` | `amd64, arm64` | `—` | `nftables` firewall, `fail2ban` (`systemd`) & pubkey-only `sshd` |
| `core` | `zram` | `amd64, arm64` | `—` | Compressed `zstd` ZRAM swap (`zram-generator` + optimal VM `sysctl`) |
| `core` | `base` | `amd64, arm64` | `—` | OS, Portage & shell essentials (`fish`, `helix`, `tmux`, `git`, `rg`) |
| `core` | `tools` | `amd64, arm64` | `—` | Interactive CLI & net tools (`bat`, `eza`, `btop`, `fzf`, `atuin`) |
| `core` | `gentoo-dev` | `amd64, arm64` | `—` | Gentoo ebuild & maintenance tools (`gentoolkit`, `pkgdev`, `mold`) |
| `core` | `dev` | `amd64, arm64` | `—` | Dev tools & runtimes (`rust-bin` USE, `jdk`, `git-delta`, `gh`) |
| `core` | `containers` | `amd64, arm64` | `—` | Docker, QEMU & Kubernetes CLI (`kubectl`, `helm`) |
| `core` | `distrobox` | `amd64, arm64` | `—` | Rootless OCI dev containers with Distrobox & Podman |
| `core` | `tailscale` | `amd64, arm64` | `—` | Zero-config WireGuard mesh VPN (Tailscale, auto-opens UDP `41641`) |
| `core` | `embedded` | `amd64` | `—` | Mobile, serial & cross-build (`scrcpy`, `crossdev`, `distcc`) |
| `desktop` | `desktop-plasma` | `amd64, arm64` | `—` | KDE Plasma Wayland, PipeWire, crisp fontconfig, Alacritty & Firefox |
| `desktop` | `cjk` | `amd64, arm64` | `—` | `USE="cjk"` & Noto CJK fonts (kept out of `core` for binpkg hits) |
| `desktop` | `media` | `amd64, arm64` | `—` | Audio/video playback & downloaders (`mpv`, `yt-dlp`, `portaudio`) |
| `desktop` | `flatpak` | `amd64, arm64` | `—` | Sandboxed desktop apps via Flatpak, XDG portals & Flathub setup |
| `extra` | `desktop-niri` | `amd64, arm64` | `+guru` | Scrollable-tiling Wayland desktop (Niri, Waybar, Fuzzel, Mako & Foot) |
| `extra` | `desktop-hyprland` | `amd64` | `+hyproverlay` | Dynamic-tiling Wayland desktop (Hyprland, Waybar, Wofi, Mako & Foot) |
| `extra` | `ai` | `amd64, arm64` | `+locez` | AI CLIs & gateway (`antigravity`, `grok`, `herdr`, `magpie`) |
| `extra` | `input` | `amd64` | `+locez` | Fcitx5 + Rime (`gentoo`) + `rime-ice` (`locez`) with Wayland env |
| `extra` | `im` | `amd64` | `+locez` | Telegram (`gentoo`) + QQ & WeChat (`locez`) |
| `extra` | `streaming` | `amd64` | `+locez` | OBS & Sunshine (`gentoo`) + `bilihud` (`locez`) |
| `extra` | `gaming` | `amd64` | `+steam-overlay,locez` | Steam, Lutris, Gamescope, Proton & 32-bit multilib |
| `extra` | `tsshd` | `amd64, arm64` | `+locez` | Weak-network UDP roaming SSH server (`trzsz-ssh`, UDP `61001-61999`) |

---

## ✦ AI-Native Workflow, Engineering & Safety Guarantees

- **Built-in Agent Skills (auto-installed by `make install`)**: Ships standard `SKILL.md` skills [`skills/locezos/`](skills/locezos/SKILL.md) (host operator) and [`skills/locezos-garden/`](skills/locezos-garden/SKILL.md) (multi-host garden architect & placement playbook). `make install` automatically links them into `~/.agents/skills` (cross-agent standard) plus any detected agent config dir (`~/.claude`, `~/.codex`, `~/.cursor`, `~/.config/opencode`, `~/.config/merry`, `~/.gemini`; or run `make install-skills` / `npx skills add locez/locezos`). Any AI agent can orient with `locezos status context --json`, edit declarative Git files, self-check with `locezos doctor verify [--weave] --json` or `locezos bloom --dry-run --diff`, and hand you a clean `git diff` + impact brief to approve.
- **Cordis-Inspired Spatiotemporal Microkernel (`kernel.py`) & 29 Acyclic Modules**: Minimalist 12-command poetic CLI backed by **29 strictly acyclic Python 3 stdlib modules**, centered on L2 `grimoire.py` (single-file `host.toml` compiler/migrator) and L2.5 `kernel.py` (inspired by Cordis, `arXiv:2608.25512`):
  - **Revertible Effects**: typed, canonical-keyed effects (`FileEffect`, `BlockEffect`, `UnitEffect`, `SecretEffect`, `TreeSyncEffect`).
  - **Reactive Coeffects**: deterministic, order-independent `FiberContext` with `provides` / `inject` / `optional` (clean graceful degradation such as `tailscale` without `firewall`, cycle rejection) and `EffectCollisionError` (spatial confluence — distinct fibers or `[etc]`/`[files]`/`[portage]` owners colliding on the same target always fail cleanly).
  - **Three-Role Seams**: clean provider/consumer boundaries across `fhs` (`FhsSeam`), `pkg` (`PackageSeam` / `PortageProvider`), `init` (`InitSeam` / `systemd`), `firewall` (`FirewallSeam` / `nftables`), `realm`, and `secrets` (`veil`).
  - **Unified Reversible `EffectLedger`**: `/var/lib/locezos/effects.json` tracks active effect keys across every seam for LIFO orphan unwinding alongside pure-Python Gentoo fast-paths, property-based tests, formal invariants ([`docs/INVARIANTS.md`](docs/INVARIANTS.md)), and a zero-dependency benchmark harness (`make bench`).
- **Automatic Public-Repo Privacy & Veil Guards**: `locezos doctor lint --strict` (and `doctor verify`) scans `hosts/*/etc/`, `host.toml`, and `[etc]`/`[files]` `source`-referenced files for private keys, secret tokens, RFC1918 LAN IPs, and UUIDs, enforces safe FHS allowlist roots (`/etc`, `/boot/loader`, `/usr/local`), owner-collision checks, and `[hardware]` single-source-of-truth hygiene, and audits `hosts/*/secrets/` + `veil.pub` so plaintext files or private keys can never sneak into Git—while `locezos garden export` strips sensitive paths and re-audits every staged file before writing.
- **Git as the Single Source of Truth (Zero-Bloat Gentoo Purity)**: Your Git repository (`locezos-blooms`) is the sole source of truth for host configuration—rolling back config changes is simply `git revert` + `locezos bloom`. Root filesystem rollback belongs to native ZFS/Btrfs snapshots rather than a duplicate Python database, and `[storage]` keeps only filesystem-agnostic `trim = true|false` (friendly to ZFS, ext4, XFS, and Btrfs alike).
- **True Add-and-Delete Convergence & Zero Collateral Overwrites**: Every managed layer converges both additions and deletions safely via `/var/lib/locezos/effects.json` and per-layer manifests without touching unmanaged system state:
  - `/etc/portage/` (`/var/lib/locezos/managed-portage.json` + `effects.json`): `bloom portage` reconciles `[portage]`-compiled files and `[etc."portage/..."]` / `[files."/etc/portage/..."]` drop-ins (`env/`, `package.env/`, `sets.conf`, `patches/`, `postsync.d/`, etc.) with automatic owner-collision checks, prunes removed declarations + empty dirs, and strictly protects `zz-autounmask`, hand-edited files (`KEEP_MODIFIED`), and unmanaged tool paths (`cross-*`, `profile/`, `savedconfig/`, `postsync.d/` unmanaged scripts, `env/clang.conf`).
  - `/etc/`, `realm`, `/boot/loader` & `/usr/local` (`/var/lib/locezos/managed-etc.json` + `effects.json`): `bloom etc` and `bloom realm` prune removed `[etc]`/`[files]` entries, mixin files, and revoked `sudoers.d/90-locezos-*` files (only when untouched on disk) + prune empty managed dirs + run safe reload hooks, validate sudoers with `visudo -cf` before installing `0440`, and reconcile/clean managed `authorized_keys` blocks.
  - Systemd units (`/var/lib/locezos/managed-services.json` + `effects.json`): `bloom services` persists the manifest before stopping services, disables orphaned LocezOS-enabled system and user units without touching unmanaged OS units, and disables remote-access/network transport units (`sshd`, `tailscaled`, `tsshd`, `systemd-networkd`, `NetworkManager`) without `--now` so active remote sessions are never cut.
  - Secrets (`/run/secrets/` + `effects.json`): `veil reveal` / `bloom veil` atomically prunes orphaned tmpfs secret files—even when the last `.age` secret is deleted from Git.
- **Anti-Clobber Kernel `.config` & Clean `@world`**: `locezos bloom` only seeds `/usr/src/linux/.config` when missing (never overwrites a modified `.config` unless you run `locezos bloom kernel`); ad-hoc `emerge` experiments stay isolated in `/var/lib/portage/world` until `locezos mix adopt` or `locezos prune`.
