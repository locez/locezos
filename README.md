<div align="center">

# ✿ LocezOS ✦

**An Opinionated, Declarative Gentoo-Based Distro · Native Portage Mixins · Magical CLI**

![Gentoo](https://img.shields.io/badge/Gentoo-Portage%20Mixins-ff9ec7?style=flat-square&logo=gentoo&logoColor=white)
![Arch](https://img.shields.io/badge/Arch-x86__64%20%7C%20aarch64-c8a2ff?style=flat-square)
![Python](https://img.shields.io/badge/CLI-Python%203%20Zero--Deps-7fe5c8?style=flat-square&logo=python&logoColor=222)

*May your kernels boot clean & builds stay green* 🌸

</div>

---

## ✿ Out of the Box

LocezOS gives you **NixOS-style declarative reproducibility** on top of **100% native Gentoo Portage**—fast signed binary packages by default, seamless source builds whenever you customize USE flags or kernels, and zero proprietary lock-in.

```text
      ✧    ✿    ✧    ✿ LocezOS · mybox
    ╭───✦───✦───╮    ────────────────────────────────────────────────
    │  ✿ ✦ ✿ ✦  │    Kernel   x86_64 · 6.18-gentoo-dist-bin
    ╰─────┬─────╯    Profile  myos-blooms:hosts/mybox
        ✧ │ ✧        Packages @profile 33 · world 0
          │          Services 4/4 ready
          ✦          Mixins   binpkg · base · tools · hardening
                     Status   ✦ In full bloom
```

### Three Clean Presets (`--preset server | desktop | minimal`)

| Preset | Included Mixins | What You Get Immediately |
| :--- | :--- | :--- |
| **`server`** *(default)* | `binpkg` · `base` · `tools` · `hardening` | VPS & headless servers: signed Gentoo binpkgs, pubkey-only `sshd`, stateful `nftables`, `fail2ban` (`systemd`), TCP BBR, modern shell & Sakura MOTD |
| **`desktop`** | `binpkg` · `base` · `tools` · `dev` · `desktop-plasma` · `media` | KDE Plasma Wayland workstation: PipeWire, SDDM, NetworkManager, Alacritty, Firefox, programming fonts, `mpv`/`yt-dlp`, dev tools & GUI/TTY `pinentry-auto` |
| **`minimal`** | `binpkg` · `base` | Clean Gentoo foundation: signed binpkgs + core OS & shell tools, ready to compose freely |

### Built-In Opinionated Touches

- **Instant Modern Shell**: `fish` + `starship` + `zoxide` + `atuin` + `helix` (`$EDITOR`) wired automatically via `/etc/fish/conf.d/60-locezos-shell.fish` (opt out anytime via `LOCEZOS_NO_SHELL_INIT=1`).
- **Smart Networking & Security**: TCP BBR (`fq` + `bbr`) via `/etc/sysctl.d/99-bbr.conf`, GUI/TTY-aware GPG `pinentry-auto`, and declarative `sshd` + `nftables` + `fail2ban` hardening on servers.
- **LocezOS Signature Mixins**: One-line opt-in stacks for **CJK + Rime IME** (`cjk`, `input`), **Desktop IM** (`im`: Telegram + QQ + WeChat), **Gaming** (`gaming`: Steam, Gamescope, Proton & 32-bit multilib), **Streaming** (`streaming`: OBS, Sunshine, `bilihud`), **Containers** (`containers`: Docker, QEMU, `kubectl`, `helm`), and **AI Coding CLIs** (`ai`).
- **Own Brand & Decoupled Garden**: Install under any command name (`make install NAME=myos`) and `seed` your own personal `garden` repository with custom mixins—track upstream `locezos` with zero merge conflicts.

---

## ✦ Quickstart

### 1. Remote one-command deploy from your workstation (even from Debian/Ubuntu!)

```bash
# Preview plan on any Linux VPS (auto-detects OS; wipes & installs Gentoo systemd via bin456789/reinstall if needed)
locezos deploy root@my-server.example.com --preset server --dry-run

# Deploy with signed Gentoo binpkgs + sshd/nftables/fail2ban hardening (add --name myos for a custom alias)
locezos deploy root@my-server.example.com --preset server --binhost official
```

### 2. Directly on a Gentoo Stage3 (`x86_64` or `arm64`)

```bash
git clone https://github.com/locez/locezos.git ~/locezos && cd ~/locezos

# Install globally (optionally with your own command alias, e.g. NAME=myos)
make install                     # or: make install NAME=myos

# Seed your own decoupled garden repository (keeps upstream ~/locezos clean & supports custom mixins!)
locezos seed ~/my-blooms         # default: ~/<alias>-blooms; auto-binds ~/.config/locezos/garden

# Scaffold a host profile (presets: server / desktop / minimal; Mainland China mirrors: --binhost ustc|tuna)
locezos init --preset server --binhost official

# Transform configs, weave packages & enable newly installed services
locezos bloom && locezos weave --sync && locezos bloom services
```

---

## ✦ Everyday Spells

```bash
# Show your magical host card & active mixins
locezos card

# Browse presets, upstream mixins & custom garden mixins
locezos mixins [--arch amd64|arm64] [--tier core|desktop|extra|garden] [--pure]

# Inspect drift across Portage, /etc, services, eselect, kernel & @world
locezos status

# Reconcile configs (<1s; or a single layer: portage / etc / services / eselect / kernel)
locezos bloom --dry-run
locezos bloom
locezos bloom etc
locezos bloom kernel             # Deploy hosts/<host>/kernel/config -> /usr/src/linux/.config

# Weave & prune packages
locezos weave [--dry-run]                  # Fast: sync Portage + install missing/changed-use @profile pkgs
locezos weave world [--sync] [--dry-run]   # Full: emerge -avuDN --with-bdeps=y @world
locezos prune [--dry-run]                  # Deselect world/profile overlaps + emerge -a --depclean

# Garden, deploy & QA spells
locezos seed [~/my-blooms]                 # Seed a standalone garden repo (with custom mixins & auto-link)
locezos init [host] [--preset server]      # Scaffold a new host with auto-detected arch, binpkg & hardening
locezos deploy root@host [--reinstall]     # Remote Gentoo reinstall (bin456789/reinstall) + LocezOS deploy
locezos lint [--strict]                    # Validate Portage profile syntax, mixins.toml & hygiene rules
locezos diff [all|portage|etc|kernel]      # Unified color diff
locezos gather [all|portage|kernel]        # Gather autounmask &/or latest kernel .config (--running for /proc/config.gz)
locezos seal                               # Seal /etc/portage & world backup archive
locezos crossdev [--dry-run]               # Provision declared cross-toolchains
locezos check                              # emerge -pvuDN @world + eix-test-obsolete
```

---

## ✦ Architecture & Mixins

- **`locezos` + `locezos_lib/`**: zero-dependency Python 3 CLI package orchestrating Portage profiles, whitelisted `/etc` configs, systemd system/user services, `eselect` defaults, tracked kernel `.config`, `crossdev` targets, garden/host scaffolding (`seed`/`init`), profile linting (`lint`), and remote SSH deployment (`deploy`).
- **`metadata/layout.conf` & `profiles/repo_name`**: native Portage profile repo (`portage-2` + `profile-set` + `profile-repo-deps`) synced to `/var/db/repos/locezos`.
- **`profiles/mixins/` & `profiles/mixins.toml`**: domain-focused composable modules (`packages` → `@profile` → `@world`, `package.use`, `package.accept_keywords`, `make.defaults`) backed by a machine-readable registry:

| Tier | Mixin | Arches | Extra Overlay | Domain |
| :--- | :--- | :--- | :--- | :--- |
| `core` | `binpkg` | `amd64, arm64` | `—` | Signed Gentoo binary packages (`getbinpkg` + `getuto`) |
| `core` | `hardening` | `amd64, arm64` | `—` | Stateful `nftables` firewall, `fail2ban` (`systemd`) & pubkey-only `sshd` |
| `core` | `base` | `amd64, arm64` | `—` | OS, Portage & shell essentials (`sudo`, `fish`, `helix`, `vim`, `tmux`, `git`, `rg`, `fd`, `htop`, `eix`, `uv`) |
| `core` | `tools` | `amd64, arm64` | `—` | Interactive CLI & net tools (`bat`, `eza`, `btop`, `jq`, `fzf`, `starship`, `atuin`, `zoxide`, `mosh`) |
| `core` | `gentoo-dev` | `amd64, arm64` | `—` | Gentoo ebuild & maintenance tools (`gentoolkit`, `genlop`, `cpuid2cpuflags`, `pkgdev`, `pkgcheck`, `mold`) |
| `core` | `dev` | `amd64, arm64` | `—` | Dev tools & runtimes (`rust-bin` USE, `openjdk-bin`, `luarocks`, `git-delta`, `gh`, `strace`) |
| `core` | `containers` | `amd64, arm64` | `—` | Docker, QEMU & Kubernetes CLI (`kubectl`, `helm`) |
| `core` | `embedded` | `amd64` | `—` | Mobile, serial & cross-build (`android-tools`, `scrcpy`, `usbmuxd`, `crossdev`, `distcc`) |
| `desktop` | `desktop-plasma` | `amd64, arm64` | `—` | KDE Plasma Wayland, PipeWire, Alacritty, Firefox & core programming fonts |
| `desktop` | `cjk` | `amd64, arm64` | `—` | `USE="cjk"` & Noto CJK fonts (kept separate from `base` so server binpkg hit rate stays high) |
| `desktop` | `media` | `amd64, arm64` | `—` | Audio/video playback & downloaders (`mpv`, `yt-dlp`, `libva-utils`, `portaudio`) |
| `extra` | `ai` | `amd64, arm64` | `+locez` | AI coding CLIs & gateway (`antigravity-cli`, `grok-cli`, `herdr`, `herdr-core`, `magpie-bin`) |
| `extra` | `input` | `amd64` | `+locez` | Fcitx5 + Rime (`gentoo`) + `rime-ice` (`locez`) |
| `extra` | `im` | `amd64` | `+locez` | Telegram (`gentoo`) + QQ & WeChat (`locez`) |
| `extra` | `streaming` | `amd64` | `+locez` | OBS Studio & Sunshine (`gentoo`) + `bilihud` (`locez`) |
| `extra` | `gaming` | `amd64` | `+steam-overlay,locez` | Steam, Lutris, Gamescope, Minecraft, Proton & 32-bit `abi_x86_32` multilib |

- **Garden / host configurations & custom mixins**:
  - Recommended split-garden mode: run `locezos seed ~/my-blooms` to scaffold your own garden repository (reference example: [**`locez/locezos-blooms`**](https://github.com/locez/locezos-blooms)). It inherits `locezos:mixins/*` cross-repo via Portage `profile-repo-deps`, and lets you define **custom mixins** under `<garden>/profiles/mixins/<name>/` (or override/extend an upstream mixin by putting `locezos:mixins/<upstream>` in its `parent` file).
  - Quickstart single-repo mode: skip `seed` and run `locezos init` directly to scaffold `profiles/hosts/<host>/` and `hosts/<host>/` inside `~/locezos`.
- **`hosts/common/`**: shared Portage `repos.conf` definitions and whitelisted public-safe `/etc` configs (`60-locezos-shell.fish`, `pinentry-auto`, `99-bbr.conf`, locale defaults, and Fish shell completions).

---

## ✦ Notes

- Unmanaged system/tool paths (`cross-*`, `profile/`, `savedconfig/`, `postsync.d/`, `env/clang.conf`) are never overwritten or deleted by `locezos bloom portage` (and `binrepos.conf/` is only managed on hosts that declare `hosts/<host>/binrepos.conf/`).
- `locezos bloom etc` installs whitelisted files individually with preserved executable bits (`0755`/`0644`) and never deletes unmanaged `/etc` files.
- `locezos bloom` only auto-seeds `/usr/src/linux/.config` when `/usr/src/linux` exists without a `.config`; it never overwrites a modified `.config` unless you explicitly run `locezos bloom kernel` (or save your live changes first via `locezos gather kernel`).
- When `emerge --autounmask-write` appends temporary rules to `/etc/portage/*/zz-autounmask`, run `locezos gather && git diff` and fold permanent rules into `profiles/mixins/` or `profiles/hosts/`.
