<div align="center">

# ✿ LocezOS ✦

**Declarative Gentoo with Sakura Magic · Native Portage Mixins · Zero-Dependency CLI**

![Gentoo](https://img.shields.io/badge/Gentoo-Native%20Portage-ff9ec7?style=flat-square&logo=gentoo&logoColor=white)
![Arch](https://img.shields.io/badge/Arch-x86__64%20%7C%20aarch64-c8a2ff?style=flat-square)
![Python](https://img.shields.io/badge/CLI-Python%203%20Stdlib-7fe5c8?style=flat-square&logo=python&logoColor=222)

*May your kernels boot clean & builds stay green* 🌸

<br/>

<img src="assets/card-preview.svg" alt="LocezOS terminal card preview" width="760"/>

</div>

---

## 🌸 What Blooms Out of the Box

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>⚡ Fast Binpkgs, Pure Gentoo Underneath</strong><br/>
      Signed Gentoo binary packages work on day one, falling back seamlessly to source builds whenever you tweak USE flags or kernels. 100% standard Portage—zero lock-in.
    </td>
    <td width="50%" valign="top">
      <strong>🪄 Modern Shell, System &amp; Wayland Defaults</strong><br/>
      <code>fish</code> + Sakura <code>starship</code> + <code>zoxide</code> + <code>atuin</code> + <code>fzf/fd</code> + <code>eza/bat</code> + TrueColor <code>tmux</code>, BBR + modern <code>sysctl</code>, bounded <code>journald</code>, crisp Fontconfig, Wayland defaults &amp; declarative <code>hardware.toml</code> auto-tuning—all non-intrusive under <code>/etc</code>.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>🛡️ Hardened Servers &amp; Cross-Module Wiring</strong><br/>
      Declarative <code>sshd</code> (pubkey-only), stateful <code>nftables</code>, and <code>fail2ban</code> rendered dynamically from <code>host.toml</code> + active mixins (adding <code>tsshd</code> or <code>containers</code> auto-wires firewall rules). Even wipe &amp; convert a Debian/Ubuntu VPS into LocezOS over SSH in one command.
    </td>
    <td width="50%" valign="top">
      <strong>🌿 Your Name, Your Garden, Your Plugins</strong><br/>
      Install under your own alias (<code>make install NAME=myos</code>), seed or clone a decoupled <code>garden</code> repo in one command (<code>garden clone</code> / <code>link</code>), ship custom presets (<code>profiles/presets.toml</code>) &amp; mixins, and drop scripts into <code>plugins/</code> for custom subcommands.
    </td>
  </tr>
</table>

### 🎀 Data-Driven Presets (`profiles/presets.toml`)

| Preset | Mixins | Ready For |
| :--- | :--- | :--- |
| **`server`** *(default)* | `binpkg` · `base` · `tools` · `hardening` · `tsshd` | Cloud VPS & headless servers (signed binpkgs, firewall, fail2ban, BBR, bounded journald, UDP `tsshd`) |
| **`desktop`** | `binpkg` · `base` · `tools` · `dev` · `desktop-plasma` · `media` | KDE Plasma Wayland workstation (PipeWire, crisp fontconfig, dev & media) |
| **`minimal`** | `binpkg` · `base` | Minimal Gentoo canvas to compose your own spells from scratch (`locezos mix ui`) |

> **✨ Custom Presets & Add-ons**: define your own presets (e.g. `homelab`, `workstation`) in `<garden>/profiles/presets.toml`, clone an existing host with `locezos init --from <host>`, or layer on `cjk` + `input` (Fcitx5 + Rime), `im` (Telegram / QQ / WeChat), `gaming` (Steam / Gamescope / Proton / 32-bit), `streaming` (OBS / Sunshine / bilihud), `containers` (Docker / QEMU / k8s), or `ai` (coding CLIs) whenever you want.

---

## ✨ Quickstart

### Remote one-command deploy (even from Debian / Ubuntu!)

```bash
# Preview deployment plan over SSH (auto-reinstalls Gentoo systemd if needed)
locezos deploy root@my-server.example.com --preset server --dry-run

# Deploy with signed binpkgs + hardening (or target a [hosts.<alias>] entry in garden.toml)
locezos deploy root@my-server.example.com --preset server --binhost official
locezos deploy beta --dry-run   # resolves ssh, port & alias from <garden>/garden.toml
```

### Directly on a Gentoo Stage3 (`x86_64` or `arm64`)

```bash
git clone https://github.com/locez/locezos.git ~/locezos && cd ~/locezos

# Install globally (optionally under your own alias, e.g. NAME=myos)
make install

# Seed a new personal garden OR clone & bind a shared one in a single command
locezos seed ~/my-blooms
# locezos garden clone https://github.com/locez/locezos-blooms.git  (or: locezos garden link ~/my-blooms)

# Initialize from a preset (or clone an existing host's stack with --from <host>)
locezos init --preset server --binhost official --with-overlays
# locezos init --from my-server --with-overlays

# Preview inline diffs, then bloom configs, weave packages & enable services
locezos bloom --dry-run --diff
locezos bloom && locezos weave --sync && locezos bloom services
```

### 🪄 Customize Any Host Like Building Blocks (`locezos mix`)

Start from any preset (or `--preset minimal`) and compose freely—no manual profile editing needed:

```bash
locezos mix                                    # Inspect active mixins, +added/-excluded pkgs & overlays
locezos mix ui [gaming|find|use|services|network|overlays]
                                               # Zero-dep full-screen TUI studio (draft mode, review & save/discard)
locezos mix search fastfetch --pick -a         # Fast eix search with mixin badges -> pick & weave
locezos mix add containers --with-overlays -a  # Add mixin(s) + auto-declare overlays + bloom & weave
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
locezos card [--json]                      # ✿ Host card & active mixins (or JSON)
locezos mixins [--arch amd64] [--pure]     # ✿ Browse presets, upstream & garden mixins
locezos mix [show|ui|search|add|rm|pick|use|service|adopt|inspect|overlay]
                                           # ✿ Compose mixins, pkgs, USE, services & overlays (-a to apply)
locezos status [--json]                    # ✧ Inspect drift across every layer (or JSON)
locezos doctor [--json] [--strict]         # ✦ Health check (dispatch-conf, news, preserved-rebuild, git, lint)
locezos context [--json]                   # ✧ Single-shot host & garden snapshot (AI-native context)
locezos verify [--weave] [--json]          # ✦ Unified pre-approval gate (strict lint + bloom plan + git + emerge -p)
locezos probe [--json]                     # ✧ Hardware probe (CPU, RAM jobs, GPU VIDEO_CARDS, laptop/BT/Wi-Fi)
locezos update [--no-bloom] [--dry-run]    # ✦ Git-pull LocezOS & garden repos, then bloom configs
locezos garden [status|doctor|bloom|update|clone|link]
                                           # ✿ Parallel fleet ops & one-command garden sharing
locezos bloom [portage|etc|services|eselect|kernel] [--dry-run] [--diff]
                                           # ✦ Reconcile configs (<1s) or preview inline diffs
locezos weave [profile|world] [--sync] [--dry-run]
                                           # ✦ Sync & install @profile (fast) or full @world
locezos prune [--dry-run]                  # ✦ Deselect redundant world entries & depclean
locezos seed [~/my-blooms]                 # ✦ Seed a personal garden repo (with custom mixins & presets)
locezos init [--preset name|--from host] [--with-overlays] [--probe|--portable]
                                           # ✦ Scaffold or clone a host profile & /etc/portage
locezos deploy <alias|root@host> [--reinstall]
                                           # ✦ Remote Gentoo reinstall + deploy (resolves garden.toml aliases)
locezos lint [--strict]                    # ✦ Validate Portage profiles, manifests & public-repo privacy
locezos completions [fish|zsh|bash]        # ✦ Thin multi-shell completions powered by '__complete'
locezos diff [all|portage|etc|kernel]      #   Unified color diff
locezos gather [all|portage|kernel]        # ✦ Gather autounmask & kernel .config (--running)
locezos seal                               # ✦ Backup /etc/portage & world to /root/
locezos crossdev [--dry-run]               #   Provision declared crossdev toolchains
locezos check                              #   emerge -pvuDN @world + eix-test-obsolete
```

---

## 🌿 Mixin Catalog

Run `locezos mixins` anytime for a live view of upstream mixins and your personal garden extensions (see live reference garden: [**`locez/locezos-blooms`**](https://github.com/locez/locezos-blooms)).

| Tier | Mixin | Arches | Extra Overlay | Summary |
| :--- | :--- | :--- | :--- | :--- |
| `core` | `binpkg` | `amd64, arm64` | `—` | Signed Gentoo binary packages (`getbinpkg` + `getuto`) |
| `core` | `hardening` | `amd64, arm64` | `—` | `nftables` firewall, `fail2ban` (`systemd`) & pubkey-only `sshd` |
| `core` | `zram` | `amd64, arm64` | `—` | Optional compressed `zstd` ZRAM swap (`zram-generator` + optimal VM `sysctl`) |
| `core` | `base` | `amd64, arm64` | `—` | OS, Portage & shell essentials (`fish`, `helix`, `tmux`, `git`, `rg`) |
| `core` | `tools` | `amd64, arm64` | `—` | Interactive CLI & net tools (`bat`, `eza`, `btop`, `fzf`, `atuin`) |
| `core` | `gentoo-dev` | `amd64, arm64` | `—` | Gentoo ebuild & maintenance tools (`gentoolkit`, `pkgdev`, `mold`) |
| `core` | `dev` | `amd64, arm64` | `—` | Dev tools & runtimes (`rust-bin` USE, `jdk`, `git-delta`, `gh`) |
| `core` | `containers` | `amd64, arm64` | `—` | Docker, QEMU & Kubernetes CLI (`kubectl`, `helm`) |
| `core` | `embedded` | `amd64` | `—` | Mobile, serial & cross-build (`scrcpy`, `crossdev`, `distcc`) |
| `desktop` | `desktop-plasma` | `amd64, arm64` | `—` | KDE Plasma Wayland, PipeWire, crisp fontconfig, Alacritty & Firefox |
| `desktop` | `cjk` | `amd64, arm64` | `—` | `USE="cjk"` & Noto CJK fonts (kept out of `core` for binpkg hits) |
| `desktop` | `media` | `amd64, arm64` | `—` | Audio/video playback & downloaders (`mpv`, `yt-dlp`, `portaudio`) |
| `extra` | `ai` | `amd64, arm64` | `+locez` | AI CLIs & gateway (`antigravity`, `grok`, `herdr`, `magpie`) |
| `extra` | `input` | `amd64` | `+locez` | Fcitx5 + Rime (`gentoo`) + `rime-ice` (`locez`) with Wayland env |
| `extra` | `im` | `amd64` | `+locez` | Telegram (`gentoo`) + QQ & WeChat (`locez`) |
| `extra` | `streaming` | `amd64` | `+locez` | OBS & Sunshine (`gentoo`) + `bilihud` (`locez`) |
| `extra` | `gaming` | `amd64` | `+steam-overlay,locez` | Steam, Lutris, Gamescope, Proton & 32-bit multilib |
| `extra` | `tsshd` | `amd64, arm64` | `+locez` | Weak-network UDP roaming SSH server (`trzsz-ssh`, UDP `61001-61999`) |

---

## ✦ AI-Native Workflow, Engineering & Safety Guarantees

- **Built-in Agent Skills (auto-installed by `make install`)**: Ships standard `SKILL.md` skills [`skills/locezos/`](skills/locezos/SKILL.md) (host operator) and [`skills/locezos-garden/`](skills/locezos-garden/SKILL.md) (multi-host garden architect & placement playbook). `make install` automatically links them into `~/.agents/skills` (cross-agent standard) plus any detected agent config dir (`~/.claude`, `~/.codex`, `~/.cursor`, `~/.config/opencode`, `~/.config/merry`, `~/.gemini`; or run `make install-skills` / `npx skills add locez/locezos`). Any AI agent can orient with `locezos context --json`, edit declarative Git files, self-check with `locezos verify [--weave] --json`, and hand you a clean `git diff` + impact brief to approve.
- **Lean, Verified & Fast Zero-Dep Core**: ~4,200 LOC across 23 strictly acyclic Python 3 stdlib modules with pure-Python Gentoo fast-paths (zero heavy imports on `__complete`, instant TUI rendering), backed by an 84-bug property-based test suite, 49 formal invariants ([`docs/INVARIANTS.md`](docs/INVARIANTS.md)), and a zero-dependency benchmark harness (`make bench`).
- **Automatic Public-Repo Privacy Lint**: `locezos lint --strict` (and `verify`) scans tracked `hosts/*/etc/` and `host.toml` files to catch private keys, secret tokens, RFC1918 LAN IPs, and UUIDs before you share or push a public garden.
- **Zero collateral overwrites & safe orphan pruning**: `locezos bloom portage` ignores unmanaged tool paths (`cross-*`, `profile/`, `savedconfig/`, `postsync.d/`, `env/clang.conf`); `locezos bloom etc` tracks managed files in `/var/lib/locezos/managed-etc.json`, pruning removed mixin files only when untouched on disk and never touching hand-edited or unmanaged `/etc` files.
- **Anti-clobber kernel `.config`**: `locezos bloom` only seeds `/usr/src/linux/.config` when missing; it never overwrites a modified `.config` unless you explicitly run `locezos bloom kernel`.
- **Clean `@world` hygiene**: ad-hoc `emerge` experiments stay isolated in `/var/lib/portage/world`, while `locezos gather` and `locezos prune` fold or trim them cleanly.
