<div align="center">

# ✿ LocezOS ✦

**Declarative Gentoo OS · Single-File `host.toml` · Native Portage Mixins**

![Gentoo](https://img.shields.io/badge/Gentoo-Native%20Portage-ff9ec7?style=flat-square&logo=gentoo&logoColor=white)
![Arch](https://img.shields.io/badge/Arch-x86__64%20%7C%20aarch64-c8a2ff?style=flat-square)
![Python](https://img.shields.io/badge/CLI-Python%203%20Stdlib-7fe5c8?style=flat-square&logo=python&logoColor=222)

*May your kernels boot clean, configs converge pure & builds stay green* 🌸

<br/>

<img src="assets/card-preview.svg" alt="LocezOS terminal card preview" width="740"/>

</div>

---

- **Pure Gentoo, Single File** — Define a whole host in `hosts/<host>/host.toml`; compiled on demand into native Portage profiles with zero generated clutter and zero lock-in.
- **Reversible Convergence** — Git is the sole source of truth (`git revert && locezos bloom`). A Cordis-inspired microkernel (`kernel.py`) converges additions **and** deletions across `/etc`, `/etc/portage`, `/boot/loader`, `/usr/local`, systemd, and `veil` secrets while protecting hand edits, vendor presets, and active remote sessions.
- **Composable & Fast** — 24 mixins + 6 presets (signed `binpkg`, `mortis` Rust frontend, UKI boot, Niri / Hyprland / Plasma, hardening, Tailscale, ZRAM, Flatpak, Distrobox), zero dependencies, `~12ms` shell completion.
- **AI-Native & Shareable** — Built-in Agent Skills (`skills/`), `status context --json`, `doctor verify`, `age`-encrypted `veil` secrets, SSH `garden deploy`, and sanitized `garden export`.

---

## Quickstart

```bash
# Install CLI, completions & Agent Skills (optional custom alias: NAME=myos)
git clone https://github.com/locez/locezos.git ~/locezos && make -C ~/locezos install

# Seed your own garden repo — or clone an existing one
locezos seed ~/my-blooms
# locezos garden clone https://github.com/locez/locezos-blooms.git

# Create a host (interactive wizard or scripted), preview diff & converge
locezos wish
# locezos seed host --preset workstation --binhost official --with-overlays
locezos bloom --dry-run --diff
locezos weave --bloom --sync
```

---

## A Host in One File (`hosts/<host>/host.toml`)

```toml
[host]
arch = "amd64"
mixins = ["binpkg", "boot-uki", "hardening", "zram", "base", "tools", "dev", "desktop-niri", "tailscale"]

[hardware]
cpu_flags = ["aes", "avx2", "fma3", "sse4_2"]
video_cards = ["amdgpu", "radeonsi"]
make_jobs = 16

[portage]
emerge_jobs = 4
v3 = true
binhost = "official"  # official | ustc | tuna | none
packages = ["app-misc/fastfetch", "media-video/mpv"]
exclude = ["net-misc/telnet-bsd"]
overlays = { guru = "auto", crossdev = "local" }
use = { "media-video/mpv" = ["vaapi", "-dvd"] }
keywords = { "gui-wm/niri::guru" = "~amd64" }
eselect = { pinentry = "pinentry-qt6" }

[services]
enable = ["docker.service"]

[users.alice]
groups = ["wheel", "video", "docker"]
shell = "/usr/bin/fish"
sudo = "wheel"
ssh_keys = ["github:alice"]

[network]
ssh_port = 2222
open_tcp_ports = [80, 443]

[etc."sysctl.d/99-custom.conf"]
content = "vm.swappiness = 10\n"

[etc."portage/env/no-lto.conf"]
content = 'CFLAGS="${CFLAGS} -fno-lto"\n'

[files."/boot/loader/loader.conf"]
content = "timeout 3\nconsole-mode max\n"
```

> Small snippets (`<= 16` lines) inline with `content`; larger or binary files reference `source = "etc/..."`. Classic multi-file hosts remain supported and migrate cleanly via `locezos garden migrate`.

---

## Commands

```bash
# Create & Compose
locezos seed [dir | host]        # Seed a garden repo or scaffold/clone a host
locezos wish [host]              # Interactive 4-step host setup wizard
locezos mix [ui|list|add|rm|...] # Compose mixins, packages, USE, services & overlays

# Apply & Maintain
locezos bloom [layer] [--diff]   # Reconcile all layers (<1s) with reversible GC
locezos weave [profile|world|sync|crossdev] [--sync] [--bloom]
locezos prune                    # Clean redundant @world entries & depclean
locezos gather [portage|kernel]  # Pull zz-autounmask & kernel .config back into Git

# Inspect & Diagnose
locezos card                     # Host summary card, badges & share snippet
locezos status [drift|probe|context]
locezos doctor [check|lint|verify]

# Secrets & Fleet
locezos veil [init|seal|reveal|status]
locezos garden [status|doctor|bloom|update|clone|link|deploy|export|migrate]
```

---

## Presets & Mixins

- **Presets** (`profiles/presets.toml`): `server` · `desktop` · `desktop-niri` · `desktop-hyprland` · `workstation` · `minimal`
- **Core mixins**: `binpkg` · `boot-uki` · `hardening` · `zram` · `base` · `tools` · `gentoo-dev` · `dev` · `containers` · `distrobox` · `tailscale` · `embedded`
- **Desktop mixins**: `desktop-plasma` · `cjk` · `media` · `flatpak`
- **Overlay mixins**: `mortis` (`+locez`) · `desktop-niri` (`+guru`) · `desktop-hyprland` (`+hyproverlay`) · `ai` · `input` · `im` · `streaming` · `gaming` (`+steam-overlay`)

Run `locezos mix list` to inspect all mixins and personal garden overrides (reference garden: [`locez/locezos-blooms`](https://github.com/locez/locezos-blooms)).

---

## Engineering Notes

- **Architecture**: 30 acyclic stdlib modules (`kernel.py` microkernel + Three-Role Seams across `fhs`, `pkg` [`PortageProvider` / Arch `PacmanProvider`], `init`, `firewall`, `realm`, `veil`). Distro-agnostic defaults live in `hosts/common/`; provider defaults stay isolated in `providers/<provider>/common/`.
- **Verification**: Property-based tests + formal invariants ([`docs/INVARIANTS.md`](docs/INVARIANTS.md)) via `make test && make lint && make bench`.
- **AI Playbook**: See [`AGENTS.md`](AGENTS.md) and built-in skills [`skills/locezos/`](skills/locezos/SKILL.md) / [`skills/locezos-garden/`](skills/locezos-garden/SKILL.md).
