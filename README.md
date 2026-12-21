# gentoo-config

Declarative, NixOS-style multi-host Gentoo Portage configuration using native Portage Profile Mixins (`portage-2` + `profile-set` + `profile-repo-deps`).

## Architecture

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
- `profiles/hosts/<host>/`: per-host entrypoints (`parent` composing Gentoo base profile + selected mixins, hardware `CPU_FLAGS_*`/`VIDEO_CARDS`/`INPUT_DEVICES`, host-only packages & masks; individual packages inherited from mixins can be excluded via `-cat/pkg` in `packages`):
  - `gentoo`: x86_64 workstation (Ryzen 9 9950X3D + RTX 5070 Ti + Radeon 610M + ZFS + XanMod)
  - `mortis`: ARM64 server/SBC (RK3588 Cortex-A76/A55 + distcc + K8s/network stack)
- `hosts/`: thin `/etc/portage` layer (`make.conf`, `repos.conf/`, `*/*::locez` wildcard keywords, `package.env`/`env/`, `zz-autounmask`), declared `crossdev.targets`, whitelisted public-safe `/etc` configs (`hosts/{common,<host>}/etc/`), declared `services` / `user-services`, and `eselect` defaults.

## Usage

```bash
# Portage configuration
make apply-dry
make backup
make apply
make crossdev-dry   # Optional: preview declared crossdev toolchains
make crossdev       # Optional: provision/update declared crossdev toolchains
make check

# Whitelisted /etc configs & systemd services (never deletes unmanaged /etc files)
make apply-etc-dry
make diff-etc
make apply-etc
make check-services
make apply-services
make check-eselect
make apply-eselect
```

## Notes

- Unmanaged system/tool paths (`cross-*`, `profile/`, `savedconfig/`, `postsync.d/`, `binrepos.conf/`, `env/clang.conf`) are never overwritten or deleted by `make apply`.
- Cross-compilation toolchains are declared per host in `hosts/<host>/crossdev.targets` and provisioned via `make crossdev` rather than tracking `crossdev`'s generated `/etc/portage/*/cross-*` files.
- When `emerge --autounmask-write` appends temporary rules to `/etc/portage/*/zz-autounmask`, run `make pull && git diff` and fold permanent rules into `profiles/mixins/` or `profiles/hosts/`.
