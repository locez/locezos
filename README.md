# gentoo-config

Declarative, NixOS-style multi-host Gentoo Portage configuration using native Portage Profile Mixins (`portage-2` + `profile-set` + `profile-repo-deps`).

## Architecture

- `metadata/layout.conf` & `profiles/repo_name`: turns this Git repository into a native Portage profile repository synced to `/var/db/repos/gentoo-config`.
- `profiles/mixins/`: cross-architecture composable modules (`packages` → `@profile` → `@world`, `package.use`, `package.accept_keywords`, `make.defaults`):
  - `common`: shared shell/CLI/Portage tools (`fish`, `helix`, `vim`, `tmux`, `ripgrep`, `fd`, `git`, `uv`, `eix`, `tsshd`, `magpie-bin`)
  - `k8s`: `kubectl`, `helm` (with `~arm64` keywords for ARM64 hosts)
  - `dev`: dev/container/embedded toolchain (`docker`, `qemu`, `rust-bin`, `pkgdev`, `mold`, `crossdev`, `distcc`, CLI utilities)
  - `desktop-plasma`: KDE Plasma Wayland, PipeWire, Fcitx5 + Rime, fonts, browsers, OBS, Sunshine
  - `gaming`: Steam, Lutris, Gamescope, Minecraft, Proton + full 32-bit `abi_x86_32` multilib list
  - `cn-apps`: QQ, WeChat, Telegram, QQMusic, Bilihud + `bwrap` sandbox rules
- `profiles/hosts/<host>/`: per-host entrypoints (`parent` composing Gentoo base profile + selected mixins, hardware `CPU_FLAGS_*`/`VIDEO_CARDS`/`INPUT_DEVICES`, host-only packages & masks):
  - `gentoo`: x86_64 workstation (Ryzen 9 9950X3D + RTX 5070 Ti + Radeon 610M + ZFS + XanMod)
  - `mortis`: ARM64 server/SBC (RK3588 Cortex-A76/A55 + distcc + K8s/network stack)
- `hosts/`: thin `/etc/portage` layer for settings outside Portage Profile spec (`make.conf`, `repos.conf/`, `*/*::locez` wildcard keywords, `package.env`/`env/`, empty `zz-autounmask` inboxes).

## Usage

```bash
# Auto-detects HOST via $(hostname), or override with HOST=gentoo / HOST=mortis
make apply-dry
make backup
make apply
make check

# After switching to profile-managed @profile, clean redundant entries from @world:
# (Optional: keep cross-aarch64-* or ad-hoc trial packages in /var/lib/portage/world)
```

## Notes

- Unmanaged system/tool paths (`cross-*`, `profile/`, `savedconfig/`, `postsync.d/`, `binrepos.conf/`, `env/clang.conf`) are never overwritten or deleted by `make apply`.
- When `emerge --autounmask-write` appends temporary rules to `/etc/portage/*/zz-autounmask`, run `make pull && git diff` and fold permanent rules into `profiles/mixins/` or `profiles/hosts/`.
