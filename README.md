<div align="center">

# ✿ LocezOS ✦

**2026 Modern Declarative Gentoo OS · Native Portage Mixins · Immutable Rings · Zero-Dependency CLI**

![Gentoo](https://img.shields.io/badge/Gentoo-Native%20Portage-ff9ec7?style=flat-square&logo=gentoo&logoColor=white)
![Arch](https://img.shields.io/badge/Arch-x86__64%20%7C%20aarch64-c8a2ff?style=flat-square)
![Python](https://img.shields.io/badge/CLI-Python%203%20Stdlib-7fe5c8?style=flat-square&logo=python&logoColor=222)

*May your kernels boot clean, rings rewind safe & builds stay green* 🌸

<br/>

<img src="assets/card-preview.svg" alt="LocezOS terminal card preview" width="760"/>

</div>

---

## 🌸 What Blooms Out of the Box

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>✨ Guided Wish, Unified Awaken &amp; Immutable Rings</strong><br/>
      Create hosts via the interactive <code>locezos wish</code> curses wizard, preview Terraform-style plans and converge every layer in one command with <code>locezos awaken</code>, and inspect or atomically roll back generations with <code>locezos rings</code> &amp; <code>locezos rewind</code> (with optional Btrfs/Snapper snapshots).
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
      <strong>🔐 Full-Stack <code>host.toml</code>, Veil Secrets &amp; Hardened Mesh</strong><br/>
      Declare <code>[system]</code>, <code>[users.&lt;name&gt;]</code> (incl. <code>github:&lt;handle&gt;</code> SSH keys &amp; <code>0440</code> sudoers), <code>[network]</code>, and <code>[storage]</code> in one file. Commit <code>age</code>-encrypted secrets safely via <code>locezos veil</code> (decrypted only into tmpfs <code>/run/secrets/</code> <code>0400</code>) and wire <code>nftables</code> + <code>tailscale</code> (auto UDP 41641) + <code>sshd</code>/<code>fail2ban</code> automatically.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>🧊 Reproducible Amber Lockfiles &amp; Shareable Bouquets</strong><br/>
      Freeze exact framework, garden, <code>::gentoo</code>, overlay commits &amp; host digests into <code>locezos.lock</code> with <code>locezos amber</code>, and share your setup with a poetic <code>locezos bouquet</code> card or privacy-audited <code>bouquet --export</code> bundle.
    </td>
    <td width="50%" valign="top">
      <strong>🌿 Bare-Metal Bootstrap, SSH Deploy &amp; Personal Gardens</strong><br/>
      Bootstrap bare-metal/LiveCD/Stage3 hosts via POSIX <code>scripts/bootstrap.sh</code>, wipe &amp; convert Debian/Ubuntu VPSes over SSH with <code>locezos deploy</code>, install under your own alias (<code>make install NAME=myos</code>), share gardens (<code>garden clone</code>/<code>link</code>), and drop custom subcommands in <code>plugins/</code>.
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

> **✨ Custom Presets & Add-ons**: define your own presets (e.g. `homelab`) in `<garden>/profiles/presets.toml`, clone an existing host with `locezos init --from <host>`, or layer on `tailscale`, `cjk` + `input` (Fcitx5 + Rime), `im` (Telegram / QQ / WeChat), `gaming` (Steam / Gamescope / Proton / 32-bit), `streaming` (OBS / Sunshine / bilihud), or `ai` (coding CLIs) whenever you want.

---

## ✨ Quickstart

### 1. Guided Setup (`locezos wish`) & Unified Convergence (`locezos awaken`)

```bash
git clone https://github.com/locez/locezos.git ~/locezos && cd ~/locezos
make install                       # optionally under your own alias: make install NAME=myos

# Seed a new personal garden OR clone & bind a shared one in one command
locezos seed ~/my-blooms
# locezos garden clone https://github.com/locez/locezos-blooms.git  (or: locezos garden link ~/my-blooms)

# Cast a new host interactively (hardware probe -> preset/petals -> system/user/SSH -> Starlight preview)
locezos wish
# Or script it non-interactively / clone a sibling host:
# locezos init --preset workstation --binhost official --with-overlays
# locezos init --from my-server --with-overlays

# Preview Terraform-style change plan across all layers, then awaken Ring #1!
locezos awaken --dry-run
locezos awaken --sync --note "initial bloom"
```

### 2. Bare-Metal / LiveCD Bootstrap & Remote One-Command Deploy

```bash
# Directly on a fresh Gentoo Stage3 / LiveCD (strict POSIX sh, zero bashisms):
sh src/locezos/scripts/bootstrap.sh --preset workstation --host orchid --dry-run
sh src/locezos/scripts/bootstrap.sh --garden https://github.com/<you>/my-blooms.git --host orchid

# Remote over SSH (even wipes & converts a Debian/Ubuntu VPS into Gentoo systemd!):
locezos deploy root@my-server.example.com --preset server --dry-run
locezos deploy root@my-server.example.com --preset server --binhost official
locezos deploy beta --dry-run      # resolves ssh, port & alias from <garden>/garden.toml
```

### 3. Full-Stack `host.toml`, Veil Secrets, Rings & Amber

```toml
# hosts/<host>/host.toml — single declarative source of truth for OS identity, users, firewall & storage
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
trim            = true             # manages fstrim.timer
btrfs_snapshots = "auto"           # none | auto | btrfs | snapper (hooked by awaken)
```

```bash
# Veil — age-encrypted secrets safe in public git (decrypted only into tmpfs /run/secrets/ 0400)
locezos veil init                                  # creates 0600 /etc/locezos/veil.key + hosts/<host>/veil.pub
locezos veil seal tailscale_authkey ./key.txt      # writes hosts/<host>/secrets/tailscale_authkey.age
locezos veil status                                # audit recipients, ciphertext & revealed tmpfs files

# Rings — inspect, diff, prune & atomically rewind immutable generations (/var/lib/locezos/rings/)
locezos rings                                      # list recorded rings & active generation
locezos rings diff 1 2                             # diff mixins, packages, /etc & services between rings
locezos rewind --dry-run && locezos rewind         # atomically roll back managed /etc to previous safe ring

# Amber & Bouquet — reproducible lockfiles + shareable sanitized recipes
locezos amber && locezos amber check --strict      # freeze & verify locezos.lock
locezos bouquet                                    # poetic terminal host card
locezos bouquet --export ./orchid-bouquet.tar.gz   # privacy-audited recipe bundle (strips secrets & keys)
```

### 4. 🪄 Customize Any Host Like Building Blocks (`locezos mix`)

Start from any preset (or `--preset minimal`) and compose freely—no manual profile editing needed:

```bash
locezos mix                                    # Inspect active mixins, +added/-excluded pkgs & overlays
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

## 📖 Grimoire of Spells

```bash
# ✨ Awakening, Generations, Secrets & Reproducibility
locezos wish [host] [--preset name] [--portable] [--non-interactive]
                                           # ✿ 4-step interactive curses setup wizard (probe -> cast)
locezos awaken [--dry-run] [--bloom-only] [--world] [--sync] [--note msg] [-y] [--json]
                                           # ✦ Lint + Terraform-style plan + full bloom/weave + record Ring
locezos rings [list|diff [a [b]]|prune [--keep N] [--dry-run]] [--json]
                                           # ✿ Inspect, diff & GC immutable system generations
locezos rewind [id] [--dry-run] [-y] [--json]
                                           # ✦ Atomically roll back managed /etc to a previous safe Ring
locezos veil [init|seal|reveal|status]     # ✦ age-encrypted repo secrets -> tmpfs /run/secrets/ (0400)
locezos amber [lock|check [--strict]|sync [--dry-run] [--force]] [--json]
                                           # ✿ Freeze, verify & sync reproducible locezos.lock
locezos bouquet [--export path] [--no-lock] [--json]
                                           # ✿ Poetic host bouquet card & privacy-audited recipe export

# 🌸 Composition, Layer Ops, AI & Fleet
locezos card [--json]                      # ✿ Host card & active mixins (or JSON)
locezos mixins [--arch amd64] [--pure]     # ✿ Browse presets, upstream & garden mixins
locezos mix [show|ui|search|add|rm|pick|use|service|adopt|inspect|overlay]
                                           # ✿ Compose mixins, pkgs, USE, services & overlays (-a to apply)
locezos bloom [portage|etc|services|eselect|kernel|realm|veil] [--dry-run] [--diff]
                                           # ✦ Reconcile config layers (<1s) or preview inline diffs
locezos weave [profile|world] [--sync] [--dry-run]
                                           # ✦ Sync & install @profile (fast) or full @world
locezos prune [--dry-run]                  # ✦ Deselect redundant world entries & depclean
locezos status [--json]                    # ✧ Inspect drift across every layer (or JSON)
locezos doctor [--json] [--strict]         # ✦ Health check (dispatch-conf, news, preserved-rebuild, git, lint)
locezos context [--json]                   # ✧ Single-shot host & garden snapshot (AI-native context)
locezos verify [--weave] [--json]          # ✦ Unified pre-approval gate (strict lint + bloom plan + git + emerge -p)
locezos probe [--json]                     # ✧ Hardware probe (CPU, RAM jobs, GPU VIDEO_CARDS, laptop/BT/Wi-Fi)
locezos update [--no-bloom] [--dry-run]    # ✦ Git-pull LocezOS & garden repos, then bloom configs
locezos garden [status|doctor|bloom|update|clone|link]
                                           # ✿ Parallel fleet ops & one-command garden sharing
locezos seed [~/my-blooms]                 # ✦ Seed a personal garden repo (with custom mixins & presets)
locezos init [--preset name|--from host] [--with-overlays] [--probe|--portable]
                                           # ✦ Scaffold or clone a host profile & /etc/portage
locezos deploy <alias|root@host> [--reinstall]
                                           # ✦ Remote Gentoo reinstall + deploy (resolves garden.toml aliases)
locezos lint [--strict]                    # ✦ Validate Portage profiles, manifests, realm, veil & privacy
locezos completions [fish|zsh|bash]        # ✦ Thin multi-shell completions powered by '__complete'
locezos diff [all|portage|etc|kernel]      #   Unified color diff
locezos gather [all|portage|kernel]        # ✦ Gather autounmask & kernel .config (--running)
locezos seal                               # ✦ Backup /etc/portage & world to /root/
locezos crossdev [--dry-run]               #   Provision declared crossdev toolchains
locezos check                              #   emerge -pvuDN @world + eix-test-obsolete
```

---

## 🌿 Mixin Catalog (24 Upstream Mixins)

Run `locezos mixins` anytime for a live view of all 24 upstream mixins and your personal garden extensions (see live reference garden: [**`locez/locezos-blooms`**](https://github.com/locez/locezos-blooms)).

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

- **Built-in Agent Skills (auto-installed by `make install`)**: Ships standard `SKILL.md` skills [`skills/locezos/`](skills/locezos/SKILL.md) (host operator) and [`skills/locezos-garden/`](skills/locezos-garden/SKILL.md) (multi-host garden architect & placement playbook). `make install` automatically links them into `~/.agents/skills` (cross-agent standard) plus any detected agent config dir (`~/.claude`, `~/.codex`, `~/.cursor`, `~/.config/opencode`, `~/.config/merry`, `~/.gemini`; or run `make install-skills` / `npx skills add locez/locezos`). Any AI agent can orient with `locezos context --json`, edit declarative Git files, self-check with `locezos verify [--weave] --json` or `locezos awaken --dry-run`, and hand you a clean `git diff` + impact brief to approve.
- **Lean, Verified & Fast Zero-Dep Core**: ~6,000 LOC across 28 strictly acyclic Python 3 stdlib modules with pure-Python Gentoo fast-paths (zero heavy imports on `__complete`, instant TUI rendering), backed by property-based tests, 64 formal invariants ([`docs/INVARIANTS.md`](docs/INVARIANTS.md)), and a zero-dependency benchmark harness (`make bench`).
- **Automatic Public-Repo Privacy & Veil Guards**: `locezos lint --strict` (and `verify`/`awaken`) scans `hosts/*/etc/` and `host.toml` for private keys, secret tokens, RFC1918 LAN IPs, and UUIDs, and audits `hosts/*/secrets/` + `veil.pub` so plaintext files or private keys can never sneak into Git—while `locezos bouquet --export` strips sensitive paths and re-audits every staged file before writing.
- **Integrity-Verified Atomic Rollback (`rings` & `rewind`)**: Every `locezos awaken` records an immutable generation under `/var/lib/locezos/rings/` with SHA-256 content-addressed blobs; `locezos rewind` pre-validates path containment and blob hashes before mutating anything, preserves hand-edited or unmanaged `/etc` files, and runs safe reload hooks.
- **Zero Collateral Overwrites & Safe Orphan Pruning**: `locezos bloom portage` ignores unmanaged tool paths (`cross-*`, `profile/`, `savedconfig/`, `postsync.d/`, `env/clang.conf`); `locezos bloom etc` tracks managed files in `/var/lib/locezos/managed-etc.json`, pruning removed mixin files only when untouched on disk; `locezos bloom realm` validates every generated sudoers rule with `visudo -cf` before installing `0440`.
- **Anti-Clobber Kernel `.config` & Clean `@world`**: `locezos bloom` only seeds `/usr/src/linux/.config` when missing (never overwrites a modified `.config` unless you run `locezos bloom kernel`); ad-hoc `emerge` experiments stay isolated in `/var/lib/portage/world` until `locezos mix adopt` or `locezos prune`.
