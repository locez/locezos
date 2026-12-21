<div align="center">

# ✿ LocezOS ✦

**An Opinionated, Declarative Gentoo-Based Distro · Native Portage Mixins · Magical CLI**

![Gentoo](https://img.shields.io/badge/Gentoo-Portage%20Mixins-ff9ec7?style=flat-square&logo=gentoo&logoColor=white)
![Arch](https://img.shields.io/badge/Arch-x86__64%20%7C%20aarch64-c8a2ff?style=flat-square)
![Python](https://img.shields.io/badge/CLI-Python%203%20Zero--Deps-7fe5c8?style=flat-square&logo=python&logoColor=222)

*May your kernels boot clean & builds stay green* 🌸

</div>

---

## ✦ Quickstart (New Gentoo / VPS)

### Remote one-command deploy from your workstation (even from Debian/Ubuntu!)

```bash
# Preview plan on any Linux VPS (auto-detects OS; wipes & installs Gentoo systemd via bin456789/reinstall if needed)
locezos deploy root@my-vps.example.com --preset vps --dry-run

# Deploy with signed Gentoo binpkgs + sshd/nftables/fail2ban hardening (add --name myos for a custom alias)
locezos deploy root@my-vps.example.com --preset vps --binhost official
```

### Or directly on a Gentoo Stage3 (x86_64 or ARM64)

```bash
git clone https://github.com/locez/locezos.git ~/locezos && cd ~/locezos

# Install globally (optionally with your own command alias, e.g. NAME=myos)
make install                     # or: make install NAME=myos

# Seed your own decoupled garden repository (keeps upstream ~/locezos clean & supports custom mixins!)
locezos seed ~/my-blooms         # default: ~/<alias>-blooms; auto-binds ~/.config/locezos/garden

# Scaffold a host profile with signed binpkgs + VPS hardening (presets: vps / server / desktop / minimal)
locezos init --preset vps --binhost official     # Mainland China mirrors: --binhost ustc or --binhost tuna

# Transform configs, weave packages & enable newly installed services
locezos bloom && locezos weave --sync && locezos bloom services
```

## ✦ Everyday Spells

```bash
# Show your magical host card & active mixins
locezos card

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

# Other spells
locezos seed [~/my-blooms]                 # Seed a standalone garden repo (with custom mixins & auto-link)
locezos init [host] [--preset vps]         # Scaffold a new host with auto-detected arch, binpkg & hardening
locezos deploy root@host [--reinstall]     # Remote Gentoo reinstall (bin456789/reinstall) + LocezOS deploy
locezos mixins [--arch amd64] [--pure]     # List upstream & custom garden mixins with arches & overlays
locezos lint [--strict]                    # Validate Portage profile syntax, mixins.toml & hygiene rules
locezos diff [all|portage|etc|kernel]      # Unified color diff
locezos gather [all|portage|kernel]        # Gather autounmask &/or latest kernel .config
locezos gather kernel --running            # Gather directly from /proc/config.gz
locezos seal                               # Seal /etc/portage & world backup archive
locezos crossdev [--dry-run]               # Provision declared cross-toolchains
locezos check                              # emerge -pvuDN @world + eix-test-obsolete
```

---

## ✦ Architecture

- **`locezos` + `locezos_lib/`**: zero-dependency Python 3 CLI package orchestrating Portage profiles, whitelisted `/etc` configs, systemd system/user services, `eselect` defaults, tracked kernel `.config`, `crossdev` targets, host scaffolding (`init`), and remote SSH deployment (`deploy`) (`Makefile` is a thin entrypoint).
- **`metadata/layout.conf` & `profiles/repo_name`**: turns this repository into a native Portage profile repo (`portage-2` + `profile-set` + `profile-repo-deps`) synced to `/var/db/repos/locezos`.
- **`profiles/mixins/` & `profiles/mixins.toml`**: domain-focused composable modules (`packages` → `@profile` → `@world`, `package.use`, `package.accept_keywords`, `make.defaults`) backed by a machine-readable registry (run `locezos mixins` to inspect):

| Tier | Mixin | Arches | Overlays | Domain |
| :--- | :--- | :--- | :--- | :--- |
| `core` | `binpkg` | `amd64, arm64` | `::gentoo` | Official Gentoo signed binary packages (`getbinpkg` + `getuto`) |
| `core` | `hardening` | `amd64, arm64` | `::gentoo` | Stateful `nftables` firewall, `fail2ban` (`systemd`), pubkey-only `sshd` |
| `core` | `base` | `amd64, arm64` | `::gentoo` | Core OS, Portage & shell essentials (`sudo`, `fish`, `vim`, `helix`, `tmux`, `git`, `rg`, `fd`, `htop`, `eix`, `uv`) |
| `core` | `tools` | `amd64, arm64` | `::gentoo` | Interactive CLI & network utilities (`bat`, `eza`, `btop`, `jq`, `fzf`, `starship`, `atuin`, `zoxide`, `mosh`) |
| `core` | `gentoo-dev` | `amd64, arm64` | `::gentoo` | Gentoo maintenance & ebuild tooling (`gentoolkit`, `genlop`, `cpuid2cpuflags`, `pkgdev`, `pkgcheck`, `mold`) |
| `core` | `dev` | `amd64, arm64` | `::gentoo` | General dev tools & runtimes (`rust-bin` USE, `openjdk-bin`, `luarocks`, `git-delta`, `gh`, `strace`) |
| `core` | `containers` | `amd64, arm64` | `::gentoo` | Docker, QEMU & Kubernetes CLI (`kubectl`, `helm`) |
| `core` | `embedded` | `amd64` | `::gentoo` | Mobile, serial, device-tree & cross-compilation (`android-tools`, `scrcpy`, `usbmuxd`, `crossdev`, `distcc`) |
| `desktop` | `desktop-plasma` | `amd64, arm64` | `::gentoo` | KDE Plasma Wayland, PipeWire, Alacritty, Firefox & core programming fonts |
| `desktop` | `cjk` | `amd64, arm64` | `::gentoo` | `USE="cjk"` & Noto CJK fonts (kept separate from `base` so VPS binpkg hit rate stays high) |
| `desktop` | `media` | `amd64, arm64` | `::gentoo` | Core playback & downloaders (`mpv`, `yt-dlp`, `libva-utils`, `portaudio`) |
| `extra` | `ai` | `amd64, arm64` | `locez` | AI coding agents & gateway (`antigravity-cli`, `grok-cli`, `herdr`, `herdr-core`, `magpie-bin`) |
| `extra` | `input` | `amd64` | `locez` | Fcitx5 + Rime + `rime-ice` Chinese input method stack |
| `extra` | `im` | `amd64` | `locez` | Instant messaging clients (`telegram-desktop-bin`, `tencent-qq`, `wechat`) |
| `extra` | `streaming` | `amd64` | `locez` | OBS Studio, Sunshine game streaming & `bilihud` danmaku HUD |
| `extra` | `gaming` | `amd64` | `steam-overlay`, `locez` | Steam, Lutris, Gamescope, Minecraft, Proton & 32-bit `abi_x86_32` multilib |

- **Garden / host configurations & custom mixins (single-repo or decoupled garden repo)**:
  - Recommended split-garden mode: run `locezos seed ~/my-blooms` to scaffold your own garden repository (reference example: [**`locez/locezos-blooms`**](https://github.com/locez/locezos-blooms)). It inherits `locezos:mixins/*` cross-repo via Portage `profile-repo-deps`, and lets you define **your own custom mixins** under `<garden>/profiles/mixins/<name>/` (or override/extend an upstream mixin by putting `locezos:mixins/<upstream>` in its `parent` file). `locezos init --mixins ...` discovers both upstream and custom garden mixins automatically.
  - Quickstart single-repo mode: skip `seed` and run `locezos init` directly to scaffold `profiles/hosts/<host>/` and `hosts/<host>/` inside `~/locezos`.
- **`hosts/common/`**: shared Portage `repos.conf` definitions and whitelisted public-safe `/etc` configs (`pinentry-auto` GUI/TTY routing, locale defaults, and Fish shell completions).

---

## ✦ Notes

- Unmanaged system/tool paths (`cross-*`, `profile/`, `savedconfig/`, `postsync.d/`, `env/clang.conf`) are never overwritten or deleted by `locezos bloom portage` (and `binrepos.conf/` is only managed on hosts that declare `hosts/<host>/binrepos.conf/`).
- `locezos bloom etc` installs whitelisted files individually with preserved executable bits (`0755`/`0644`) and never deletes unmanaged `/etc` files.
- `locezos bloom` only auto-seeds `/usr/src/linux/.config` when `/usr/src/linux` exists without a `.config`; it never overwrites a modified `.config` unless you explicitly run `locezos bloom kernel` (or save your live changes first via `locezos gather kernel`).
- When `emerge --autounmask-write` appends temporary rules to `/etc/portage/*/zz-autounmask`, run `locezos gather && git diff` and fold permanent rules into `profiles/mixins/` or `profiles/hosts/`.
