# gentoo-config

Declarative, NixOS-style multi-host Gentoo system configuration powered by native Portage Profile Mixins (`portage-2` + `profile-set` + `profile-repo-deps`) and the zero-dependency `./locezos` Python CLI.

## Architecture

- `locezos`: zero-dependency Python 3 CLI orchestrating Portage profiles, whitelisted `/etc` files, systemd services, `eselect` defaults, and `crossdev` targets (`Makefile` is a thin wrapper forwarding `make <target>` to `./locezos`).
- `metadata/layout.conf` & `profiles/repo_name`: turns this Git repository into a native Portage profile repository synced to `/var/db/repos/gentoo-config`.
- `profiles/mixins/`: cross-architecture, domain-focused composable modules (`packages` → `@profile` → `@world`, `package.use`, `package.accept_keywords`, `make.defaults`):
  - `base`: core OS, Gentoo & shell essentials (`sudo`, `fish`, `vim`, `helix`, `tmux`, `git`, `ripgrep`, `fd`, `htop`, `fastfetch`, `eix`, `uv`, `tsshd`)
  - `tools`: everyday interactive shell & network utilities (`bat`, `eza`, `dust`, `btop`, `jq`, `tree`, `fzf`, `starship`, `atuin`, `zoxide`, `yadm`, `mosh`)
  - `gentoo-dev`: Gentoo maintenance & overlay tooling (`gentoolkit`, `genlop`, `cpuid2cpuflags`, `smart-live-rebuild`, `pkgdev`, `pkgcheck`, `pycargoebuild`, `mold`)
  - `dev`: general languages, git helpers & debugging (`rust-bin` USE, `openjdk-bin`, `luarocks`, `git-delta`, `github-cli`, `strace`, `bbe`)
  - `ai`: AI coding agents & local gateway (`antigravity-cli`, `grok-cli`, `herdr`, `herdr-core`, `magpie-bin`)
  - `containers`: Docker, QEMU & Kubernetes CLI (`kubectl`, `helm` with `~arm64` keywords)
  - `embedded`: mobile, serial, device-tree & cross-compilation (`android-tools`, `scrcpy`, `usbmuxd`, `minicom`, `dtc`, `u-boot-tools`, `crossdev`, `distcc`)
  - `desktop-plasma`: KDE Plasma Wayland, terminals, fonts, browsers, PipeWire & remote desktop
  - `input`: desktop input methods & UX (Fcitx5 + Rime)
  - `im`: instant messaging clients (`telegram-desktop-bin`, `tencent-qq`, `wechat`)
  - `media`: music, video playback & lyrics overlay (`mpv`, `yt-dlp`, `cider`, `qqmusic`, `kotonoha`)
  - `streaming`: OBS, Sunshine game streaming & `bilihud` danmaku HUD
  - `gaming`: Steam, Lutris, Gamescope, Minecraft, Proton + 32-bit `abi_x86_32` multilib list
- `profiles/hosts/<host>/`: per-host entrypoints (`parent` composing Gentoo base profile + selected mixins, hardware `CPU_FLAGS_*`/`VIDEO_CARDS`/`INPUT_DEVICES`, host-only packages & masks; inherited packages can be excluded via `-cat/pkg` in `packages`):
  - `gentoo`: x86_64 workstation (Ryzen 9 9950X3D + RTX 5070 Ti + Radeon 610M + ZFS + XanMod)
  - `mortis`: ARM64 server/SBC (RK3588 Cortex-A76/A55 + distcc + K8s/network stack)
- `hosts/`: thin `/etc/portage` overrides, whitelisted public-safe `/etc` files (`hosts/{common,<host>}/etc/`), declared `services` / `user-services` (prefix with `-` to disable conflicting units), `eselect` defaults, and `crossdev.targets`.

## Usage

```bash
# Full drift overview (Portage, /etc, services, eselect, @profile vs world)
./locezos status               # or: make status

# Reconcile everything in one shot (like nixos-rebuild switch)
./locezos switch --dry-run     # preview all changes (no sudo)
./locezos switch               # or: make switch

# Scoped operations (override host with -H/--host or HOST=...)
./locezos diff [all|portage|etc]
./locezos apply [all|portage|etc|services|eselect] [--dry-run]
./locezos backup
./locezos pull
./locezos crossdev [--dry-run]
./locezos check
```

## Notes

- Unmanaged system/tool paths (`cross-*`, `profile/`, `savedconfig/`, `postsync.d/`, `binrepos.conf/`, `env/clang.conf`) are never overwritten or deleted by `./locezos apply portage`.
- `./locezos apply etc` installs whitelisted files individually with preserved executable bits (`0755`/`0644`) and never deletes unmanaged `/etc` files.
- When `emerge --autounmask-write` appends temporary rules to `/etc/portage/*/zz-autounmask`, run `./locezos pull && git diff` and fold permanent rules into `profiles/mixins/` or `profiles/hosts/`.
