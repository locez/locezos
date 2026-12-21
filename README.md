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
- **`profiles/mixins/`**: cross-architecture, domain-focused composable modules (`packages` → `@profile` → `@world`, `package.use`, `package.accept_keywords`, `make.defaults`):

| Mixin | Domain |
| :--- | :--- |
| `binpkg` | Official Gentoo signed binary packages (`FEATURES="getbinpkg binpkg-request-signature"` + `getuto`; ideal for VPS & fast setups) |
| `hardening` | Declarative server/VPS hardening (`nftables` stateful firewall, `fail2ban` w/ systemd+nftables, pubkey-only `sshd`) |
| `base` | Core OS, Gentoo & shell essentials (`sudo`, `fish`, `vim`, `helix`, `tmux`, `git`, `ripgrep`, `fd`, `htop`, `eix`, `uv`, `tsshd`) |
| `tools` | Everyday interactive shell & network utilities (`bat`, `eza`, `dust`, `btop`, `jq`, `fzf`, `starship`, `atuin`, `zoxide`, `yadm`, `mosh`) |
| `gentoo-dev` | Gentoo maintenance & overlay tooling (`gentoolkit`, `genlop`, `cpuid2cpuflags`, `smart-live-rebuild`, `pkgdev`, `pkgcheck`, `mold`) |
| `dev` | General languages, git helpers & debugging (`rust-bin` USE, `openjdk-bin`, `luarocks`, `git-delta`, `github-cli`, `strace`, `bbe`) |
| `ai` | AI coding agents & local gateway (`antigravity-cli`, `grok-cli`, `herdr`, `herdr-core`, `magpie-bin`) |
| `containers` | Docker, QEMU & Kubernetes CLI (`kubectl`, `helm` with `~arm64` keywords) |
| `embedded` | Mobile, serial, device-tree & cross-compilation (`android-tools`, `scrcpy`, `usbmuxd`, `minicom`, `dtc`, `u-boot-tools`, `crossdev`, `distcc`) |
| `desktop-plasma` | KDE Plasma Wayland, terminals, fonts, browsers, PipeWire & remote desktop |
| `input` | Desktop input methods & UX (Fcitx5 + Rime) |
| `im` | Instant messaging clients (`telegram-desktop-bin`, `tencent-qq`, `wechat`) |
| `media` | Music, video playback & lyrics overlay (`mpv`, `yt-dlp`, `cider`, `qqmusic`, `kotonoha`) |
| `streaming` | OBS, Sunshine game streaming & `bilihud` danmaku HUD |
| `gaming` | Steam, Lutris, Gamescope, Minecraft, Proton + 32-bit `abi_x86_32` multilib list |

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
