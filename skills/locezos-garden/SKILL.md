---
name: locezos-garden
description: Architect, curate, and maintain a LocezOS personal garden repository (multi-host Gentoo fleet) and upstream mixin boundaries. Use when deciding what belongs in upstream locezos vs garden mixins vs host overrides, refactoring duplicated host configs into mixins, structuring full-stack host.toml ([system]/[users]/[network]/[storage]), managing veil secrets, pinning amber lockfiles, sharing bouquets, auditing fleet health with garden doctor, folding zz-autounmask, or enforcing declarative Gentoo hygiene and privacy rules.
---

# LocezOS Garden — Declarative Fleet Architect & Steward Skill

Use this skill when **designing, refactoring, or auditing** a LocezOS garden repository (e.g. `~/locezos-blooms` or any user's `<name>-blooms`), or deciding the exact boundary between upstream `locezos`, personal garden mixins, and single-host configs.

## 1. The Five-Layer Placement Decision Tree (What Goes Where, and WHY)

Whenever you add, move, or refactor a package, USE flag, `/etc` file, service, secret, or hardware rule, walk this decision tree from top to bottom and stop at the **first** layer that matches:

### Layer 1 — Upstream `locezos` Mixin (`<locezos>/profiles/mixins/<domain>/`)
- **Put it here when**: The capability is **generic and reusable for any LocezOS user** (24 upstream mixins, e.g. `boot-uki`, `hardening`, `zram`, `containers`, `distrobox`, `tailscale`, `flatpak`, `desktop-plasma`, `desktop-niri`, `desktop-hyprland`, `gaming`), with zero personal preference baked in.
- **Strict rules & WHY**:
  - `core` and `desktop` tiers MUST stay **100% pure `::gentoo`** (no third-party overlays) so any fresh Gentoo install works out of the box without extra repos (`extra` tier mixins like `desktop-niri` (`+guru`) and `desktop-hyprland` (`+hyproverlay`) explicitly declare their overlays).
  - `core` mixins MUST stay **`binpkg_friendly = true`**: avoid global `USE` flags in `make.defaults` because global USE changes invalidate official Gentoo binary package hashes and trigger slow source rebuilds on small VPSes.
  - Every upstream mixin directory MUST be registered in `profiles/mixins.toml` (`tier`, `arches`, `overlays`, `binpkg_friendly`, `services`, `summary`, plus optional `open_tcp`, `open_udp`, `forward_policy`—e.g. `tailscale` declares `open_udp = [41641]`, `containers` declares `forward_policy = "accept"`).
  - Cross-module `/etc` configs that depend on host ports or sibling mixins belong as `etc/*.tmpl` (e.g. `hardening/etc/nftables.conf.tmpl`), never duplicated per host.

### Layer 2 — Garden Mixin Override (`<garden>/profiles/mixins/<same-name>/` with `parent: locezos:mixins/<same-name>`)
- **Put it here when**: You want to **customize an upstream domain with your personal taste across your own fleet** (e.g., adding Ghostty + Chrome + YubiKey to your `desktop-plasma` or `desktop-niri`, adding LXGW WenKai font to your `cjk`, adding `yadm` to your `tools`).
- **WHY**: Keeps upstream `locezos` clean and generic so `locezos update` (`git pull --ff-only`) NEVER has merge conflicts, while every host in your garden automatically inherits your personal baseline.
- Register extra metadata (especially `overlays` or `summary`) in `<garden>/profiles/mixins.toml` so `locezos mixins`, `locezos wish`, and `locezos mix add --with-overlays` stay accurate.

### Layer 3 — Garden Custom Mixin & Presets (`<garden>/profiles/mixins/<custom>/` & `<garden>/profiles/presets.toml`)
- **Put it here when**: A personal/organizational stack is **shared by 2 or more hosts** in your garden (e.g., `homelab`, `k8s-node`, `work-vpn`, `media-server`) and does not belong upstream.
- **Custom presets**: Define or override named mixin bundles in `<garden>/profiles/presets.toml` (merged with the 6 upstream presets: `server`, `desktop`, `desktop-niri`, `desktop-hyprland`, `workstation`, `minimal`) so any machine can bootstrap via `locezos wish`, `locezos init --preset <name> [--with-overlays]`, `src/locezos/scripts/bootstrap.sh --preset <name>`, or `locezos init --from <existing-host>`.
- **Rule of Two**: If you see the same 3+ packages, services, or `/etc` drop-ins copy-pasted across two `hosts/<h>/` directories, extract them into a garden custom mixin and reference `../../mixins/<custom>` from both hosts' `parent` files!

### Layer 4 — Garden Shared Defaults (`<garden>/hosts/common/` & `<garden>/locezos.lock`)
- **Put it here when**: A non-Portage-profile file applies to **every single host** in your garden regardless of mixins—specifically shared `repos.conf/*.conf` (e.g. a private/personal overlay declaration) or fleet-wide `/etc` drop-ins (`hosts/common/etc/`), plus the fleet-wide reproducible lockfile `<garden>/locezos.lock` managed by `locezos amber`.
- **WHY**: Remember the 4-layer `/etc` merge priority:
  `framework common/etc` → `active mixins/etc` → `garden common/etc` → `host/etc` (last wins).

### Layer 5 — Single-Host Config (`<garden>/profiles/hosts/<host>/` & `<garden>/hosts/<host>/`)
- **Put it here when**: The setting is **strictly specific to ONE physical machine or VPS**:
  - `profiles/hosts/<host>/parent`: Base Gentoo profile + ordered list of mixins.
  - `profiles/hosts/<host>/make.defaults`: Hardware-specific `CPU_FLAGS_*`, `VIDEO_CARDS`, `L10N`.
  - `profiles/hosts/<host>/packages`: Host-only additions or `-cat/pkg` exclusions of inherited mixin packages (must be alphabetically sorted!).
  - `profiles/hosts/<host>/package.use` / `package.mask`: Host-only per-package tweaks (no `*/*`, no `USE_EXPAND:`).
  - `hosts/<host>/make.conf`: Host `MAKEOPTS`, `EMERGE_DEFAULT_OPTS` (`--jobs`), `COMMON_FLAGS`, mirrors.
  - `hosts/<host>/host.toml`: Full-stack structured host spec:
    - `[system]` (`hostname`, `timezone`, `locale`, `keymap`, `kernel` in `bin|uki|custom`).
    - `[users.<name>]` (non-`root`: `groups`, `shell`, `ssh_keys` incl. `github:<handle>`, `sudo` in `none|wheel|nopasswd`).
    - `[network]` (`ssh_port`, `open_tcp_ports`, `open_udp_ports`, `forward_policy`)—avoid duplicating `nftables.conf` / `10-sshd.local` / `90-locezos-hardening.conf` unless you genuinely need custom raw nftables rules.
    - `[storage]` (`trim`, `btrfs_snapshots` in `none|auto|btrfs|snapper`).
  - `hosts/<host>/veil.pub` & `hosts/<host>/secrets/*.age`: Per-host `age`-encrypted secrets managed by `locezos veil` (decrypted only to tmpfs `/run/secrets/` `0400` at `bloom veil` / `awaken`; never commit `veil.key` or plaintext files).
  - `hosts/<host>/services` & `user-services`: Host-only enabled units or `-unit` disables overriding a mixin.
  - `hosts/<host>/etc/`: Truly host-unique static files (`motd`, custom hardware udev/modprobe rules, static `nftables.conf` override).
  - `hosts/<host>/kernel/config`: Optional tracked custom kernel `.config`.

### Temporary Sandbox — `/var/lib/portage/world` (Not in Git)
- **Use when**: Testing a package for 10 minutes with `sudo emerge -av <pkg>`.
- **WHY**: Keeping experiments out of Git prevents profile rot. Once proven, run `locezos mix adopt <pkg> --apply`; if discarded, run `sudo emerge --deselect <pkg> && locezos prune`.

---

## 2. File-Type Rules & Rationale (No Guesswork)

| File / Mechanism | Allowed Content | Forbidden / Anti-Pattern |
| :--- | :--- | :--- |
| `profiles/.../packages` | Sorted `cat/pkg` or `-cat/pkg` (single file) | Never a directory; never include `::overlay` suffix here. |
| `profiles/.../package.use` | `cat/pkg flag -flag` | Never `*/*` wildcards; never `VIDEO_CARDS: amdgpu` (`USE_EXPAND:` colon syntax). |
| `profiles/.../package.accept_keywords` | Documented `# reason` + `cat/pkg ~arch` | Never `*/*` wildcards; never undocumented keywords. |
| `hosts/<h>/package.accept_keywords/00-overlays` | `cat/pkg::<ov> ~arch` (or `*/*::locez ~arch`) | Don't wildcard huge third-party overlays like `*/*::guru` unless explicitly intended. |
| `hosts/<h>/*/zz-autounmask` | Temporary Portage autounmask inbox | Don't let rules pile up here permanently—fold them into the proper mixin or host profile! |
| `hosts/<h>/host.toml` | `[system]`, `[users.<name>]`, `[network]`, `[storage]` | Never manage `[users.root]`; never commit raw private keys or internal LAN IPs in public gardens. |
| `hosts/<h>/veil.pub` & `hosts/<h>/secrets/*.age` | Public `age1...`/`ssh-...` recipients & valid `age` ciphertexts (`locezos veil`) | Never commit `veil.key`, `AGE-SECRET-KEY-*`, non-`.age` files, symlinks, or subdirectories under `secrets/`. |
| `<garden>/locezos.lock` | Deterministic lockfile generated by `locezos amber` | Don't hand-edit digests; refresh via `locezos amber` and audit with `locezos amber check --strict`. |
| `profiles/presets.toml` | Named host presets (`mixins = [...]`, `summary = "..."`) for `wish`, `init --preset` & `mixins` | Never hardcode presets in Python; gardens may add or override presets in `<garden>/profiles/presets.toml`. |
| `profiles/hardware.toml` | Declarative hardware auto-tuning rules (`when`, `mixins`, `packages`, `package_use`, `services`, `note`) | Never hardcode hardware `if/else` in Python; gardens may override/extend rules in `<garden>/profiles/hardware.toml`. |
| `<garden>/garden.toml` | Optional `[hosts.<name>]` (`ssh`, `port`, `alias`, `local`) for `locezos garden` & `locezos deploy <alias>` | Never commit credentials or sensitive internal IPs if the garden repo is public. |
| Managed `/etc` files | Non-intrusive `.d/` drop-ins & clean configs | **NEVER** manage `/etc/gitconfig` (use `/etc/locezos/gitconfig` + `/etc/skel/.gitconfig`); removed managed files are auto-pruned via `/var/lib/locezos/managed-etc.json` only if untouched. |

---

## 3. Garden Maintenance & Hygiene Rituals

Run these checks periodically or whenever reorganizing a garden:

1. **Fleet-wide health, lockfile & drift audit**:
   ```bash
   locezos garden status
   locezos garden doctor --strict
   locezos amber check --strict      # detect framework/garden/overlay/host digest drift vs locezos.lock
   locezos veil status               # verify encrypted secrets, recipients & tmpfs orphans
   locezos verify --json
   locezos awaken --dry-run          # Terraform-style convergence preview before applying
   ```
   *(On a new machine, onboard an existing shared garden via `locezos garden clone <git-url> [dest]`, `locezos garden link [path]`, or bare-metal `sh src/locezos/scripts/bootstrap.sh --garden <git-url> --host <name>`.)*
2. **Pin & share host recipes safely**:
   - After fleet updates stabilize, run `locezos amber` to update `<garden>/locezos.lock` and commit it alongside host changes (`locezos amber sync` restores exact git commits on another machine).
   - Share a single host publicly with `locezos bouquet` or `locezos bouquet --export <dir|.tar.gz>` (automatically strips `secrets/`, `*.age`, private keys & raw SSH pubkeys, and runs the privacy guard on every staged file).
3. **Prune stale generations (`rings`), keywords & ad-hoc `@world` drift**:
   - Keep `/var/lib/locezos/rings/` tidy with `locezos rings prune --keep 10 --dry-run` (preserves the active ring and GCs unreferenced blobs).
   - Check `locezos status` for `adhoc` `@world` entries (`locezos mix adopt` or `emerge --deselect && locezos prune`).
   - Run `eix-test-obsolete` (or `locezos check`) periodically to remove `~arch` keywords for packages that have stabilized in `::gentoo`.
4. **Fold `zz-autounmask` cleanly**:
   - Inspect `hosts/<host>/package.{use,accept_keywords}/zz-autounmask`.
   - Move permanent rules to the owning mixin (`profiles/mixins/<m>/`) or host profile (`profiles/hosts/<h>/`) with a `# reason` comment, then leave `zz-autounmask` as just its header comment.
5. **Deduplicate across hosts**:
   - Audit `profiles/hosts/*/packages` and `hosts/*/services`: when 2+ hosts carry the same package/service/config group, hoist it into `<garden>/profiles/mixins/<name>/` and verify with `locezos verify`.
6. **Public Privacy & Veil Audit (before every commit & push)**:
   - Run `locezos lint --strict` (automatically scans `hosts/*/etc/` and `host.toml` for private keys, secret tokens, RFC1918 LAN IPs, and UUIDs, and verifies `hosts/*/veil.pub` + `hosts/*/secrets/*.age` contain zero plaintext leaks) and review `git diff` on the garden repo before pushing.
7. **Always end with `locezos verify` / `awaken --dry-run` + Human Review**:
   - After any garden refactor, run `locezos --host <h> verify` for every affected host (and `locezos lint --strict`), present `git diff --stat` + impact summary, and wait for human confirmation before running `locezos awaken` or pushing.
