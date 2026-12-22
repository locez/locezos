---
name: locezos
description: Operate and declaratively modify a LocezOS (declarative Gentoo) host. Use when installing/removing packages, toggling mixins, configuring USE flags, systemd services, full-stack host.toml ([system]/[users]/[network]/[storage]), age-encrypted veil secrets, managed /etc configs, debugging Portage conflicts, running wish/awaken/rings/rewind, freezing amber lockfiles, exporting bouquets, upgrading @profile/@world, or provisioning hosts via LocezOS. Enforces the AI-edit + verify + human-review workflow.
---

# LocezOS — Declarative Gentoo Host Operator Skill

You are operating a **LocezOS** system (modern declarative Gentoo built on 100% native Portage profiles + Git-tracked host definitions + immutable Rings). **Never apply blind ad-hoc mutations to `/etc` or `/var/lib/portage/world` when a clean declarative change belongs in Git.**

## Core Operating Loop (Follow Strictly)

1. **Orient in ONE call** — inspect the full host state before editing anything:
   ```bash
   locezos [--host <host>] context --json
   ```
   This single JSON snapshot gives you exact paths (`framework_root`, `garden_root`, `host_dir`, `profile_dir`), target `arch`, local `hardware` (only when local), `active_mixins`, `available_mixins`, `packages` (`host_added`, `host_excluded`, `missing`, `adhoc_world`), `host_use_rules`, `services`, `network`, `overlays`, `drift`, `doctor`, and `git` state.

2. **Decide WHERE the change belongs** (see Placement Rules below; for fleet/garden architecture or refactoring across multiple hosts, also load the `locezos-garden` skill).

3. **Make clean declarative edits**:
   - Prefer `locezos mix` primitives for standard host mutations (they maintain sorted formatting, Portage profile syntax, and overlay keyword hygiene automatically):
     - Mixins / packages: `locezos mix add <mixin | cat/pkg | cat/pkg::overlay>` / `locezos mix rm ...` (24 upstream mixins incl. modern `boot-uki`, `desktop-niri`, `desktop-hyprland`, `flatpak`, `distrobox`, `tailscale`)
     - Cherry-pick 1 pkg (+ its USE & keywords) from an inactive mixin: `locezos mix pick <mixin> <pkg>`
     - Per-package USE flags: `locezos mix use <cat/pkg> <flag...> [--rm]` (check valid flags first via Portage `IUSE` or `locezos __complete bash "" -- mix use <cat/pkg>`)
     - Systemd units: `locezos mix service enable|disable|rm <unit...> [--user]`
     - Overlays: `locezos mix overlay add <name> [git-uri]` / `rm <name>`
     - Promote ad-hoc `@world` packages into `@profile`: `locezos mix adopt <cat/pkg> [--apply]`
   - For OS identity, users, firewall & storage, edit `hosts/<host>/host.toml`:
     - `[system]`: `hostname`, `timezone` (IANA), `locale`, `keymap`, `kernel` (`bin` | `uki` | `custom`).
     - `[users.<name>]` *(never `root`)*: `groups`, `shell`, `ssh_keys` (SSH pubkeys or `github:<handle>`), `sudo` (`none` | `wheel` | `nopasswd` — `visudo -cf`-validated `0440` sudoers).
     - `[network]`: `ssh_port`, `open_tcp_ports`, `open_udp_ports`, `forward_policy` (`bloom etc` dynamically renders `sshd`, `fail2ban`, and `nftables` from `hardening/etc/*.tmpl`, auto-wiring active mixins like `tailscale` UDP `41641` and `tsshd`).
     - `[storage]`: `trim` (manages `fstrim.timer`), `btrfs_snapshots` (`none` | `auto` | `btrfs` | `snapper` — hooked during `awaken`).
   - For encrypted secrets (safe in public Git!), use `locezos veil`:
     - `locezos veil init [--ssh <pub>|--key <path>]`, `locezos veil seal <name> [src_file]` (writes `hosts/<host>/secrets/<name>.age`), `locezos veil status [--json]`. Decrypted only into tmpfs `/run/secrets/<name>` (`0400`) on `veil reveal` / `bloom veil` / `awaken`.
   - For custom `/etc` drop-ins, edit under `hosts/<host>/etc/` (or a mixin's `etc/`). For low-level Portage settings (`make.conf`, `make.defaults`, `package.mask`, `env/`), edit the host files directly.

4. **Run the Verification Gate BEFORE touching the live OS**:
   ```bash
   locezos [--host <host>] verify [--weave] [--json]
   locezos [--host <host>] awaken --dry-run         # Terraform-style full-layer plan + preflight lint
   locezos [--host <host>] bloom --dry-run --diff   # optional inline unified diff preview
   ```
   - `verify` runs strict schema, Portage profile, realm (`host.toml`), veil (`secrets/*.age` & `veil.pub`), and public-repo privacy lint, computes exact `bloom --dry-run` impact (`portage`, `/etc` + `[PRUNE]`/`[KEEP]` + reload hooks, `services`, `eselect`, `kernel`), reports `git status`, and with `--weave` runs non-destructive `emerge -pv @profile` (use `awaken --dry-run` or `bloom realm|veil --dry-run` to preview `realm`/`veil` actions).
   - **Fix EVERY `lint` error or warning before proceeding.**

5. **Present a Concise Review Brief to the Human, then WAIT for Approval** (unless the user explicitly asked you to apply immediately):
   - Show: (a) what files changed (`git diff`), (b) `verify` / `awaken --dry-run` result (packages to emerge/depclean, `/etc` files & hooks, realm/veil actions, services toggled).
   - Never run destructive or system-mutating commands (`awaken`, `bloom`, `weave`, `prune`, `rewind`, `veil reveal`, `amber sync`, `deploy --reinstall`) without user intent/approval.

6. **Apply, Record a Ring & Confirm**:
   - **Preferred unified apply (records an immutable Ring for rollback)**:
     - Full convergence (configs + realm + veil + `@profile` packages + optional Btrfs/Snapper snapshot): `locezos awaken [--sync] [--note "..."]`.
     - Config-only convergence with a Ring snapshot: `locezos awaken --bloom-only [--note "..."]`.
     - Full `@world` upgrade with a Ring: `locezos awaken --world --sync`.
   - **Targeted layer steps** (when a full Ring is unnecessary): `locezos bloom [portage|etc|services|eselect|kernel|realm|veil]`, `locezos weave`, or `locezos prune` after removals.
   - **Safe atomic rollback**: `locezos rings` / `locezos rings diff <a> <b>`, then `locezos rewind [id] --dry-run` -> `locezos rewind [id]` (SHA-256 verified, preserves hand-edited `/etc` files).
   - **Reproducibility & sharing**: `locezos amber` (freeze `locezos.lock`), `locezos amber check --strict`, and `locezos bouquet [--export <path>]` (privacy-audited recipe bundle).
   - If `emerge` wrote `._cfg0000_*` autounmask updates: notify user to run `sudo dispatch-conf`, then `locezos gather portage` and fold permanent rules into the proper profile/mixin.

## Quick Placement Rules (What Goes Where & Why)

| Change Type | Exact Target File / Command | Why |
| :--- | :--- | :--- |
| Host-only package or `-cat/pkg` exclusion | `<garden>/profiles/hosts/<host>/packages` | Single-host `@profile` ownership; must stay alphabetically sorted. |
| Per-package USE flag | `<garden>/profiles/hosts/<host>/package.use` | Portage profile forbids `*/*` wildcards and `USE_EXPAND:` colon syntax. |
| `VIDEO_CARDS`, `CPU_FLAGS_*`, `L10N` | `<garden>/profiles/hosts/<host>/make.defaults` | `USE_EXPAND` variables are only valid in `make.defaults` / `make.conf`. |
| Single overlay package `~arch` keyword | `<garden>/hosts/<host>/package.accept_keywords/00-overlays` | Avoids unlocking `*/*::<third-party>` globally while keeping profiles clean. |
| System identity, users, firewall & storage | `<garden>/hosts/<host>/host.toml` (`[system]`, `[users.<name>]`, `[network]`, `[storage]`) | Single source of truth rendered into `hostname`/`locale`/`vconsole`/`sudoers.d`/`authorized_keys`, `sshd`/`fail2ban`/`nftables`, and TRIM/snapshots. |
| Encrypted host secrets | `<garden>/hosts/<host>/secrets/<name>.age` + `veil.pub` (`locezos veil`) | Safe in public Git; decrypted only into tmpfs `/run/secrets/` (`0400`) on `bloom veil` / `awaken`. |
| System / user systemd units | `<garden>/hosts/<host>/services` or `user-services` | Prefix with `-` to override/disable a unit enabled by a mixin. |
| Managed `/etc` config override | `<garden>/hosts/<host>/etc/<path>` | Prefer `.d/` drop-ins; tracked in `/var/lib/locezos/managed-etc.json`. **NEVER overwrite `/etc/gitconfig`**. |
| Guided or scripted host bootstrap | `locezos wish` · `locezos init --preset <name>\|--from <host>` · `src/locezos/scripts/bootstrap.sh` | Interactive curses wizard or scripted preset (`server`, `desktop`, `desktop-niri`, `desktop-hyprland`, `workstation`, `minimal`); `--probe`/`--portable` prevents hardware bleed. |
| Immutable generations & lockfile | `/var/lib/locezos/rings/` (`awaken`/`rings`/`rewind`) · `<garden>/locezos.lock` (`amber`) | Atomic SHA-256 `/etc` rollback + deterministic repo/overlay/host-digest pinning. |
| Remote deploy / garden onboarding | `locezos deploy <alias\|root@host>` · `locezos garden clone <url>` / `link [path]` · `locezos bouquet --export` | `deploy` resolves `garden.toml` aliases; `bouquet --export` creates sanitized shareable bundles. |
| Quick 5-minute trial package | `sudo emerge -av <pkg>` (stays in `@world`) | Isolated sandbox; later `locezos mix adopt` or `emerge --deselect && locezos prune`. |

## Hard Safety & Privacy Guardrails
- **Public repo & Veil hygiene**: NEVER write plaintext secrets, API tokens, private keys (`veil.key`, `AGE-SECRET-KEY-*`), personal LAN IPs, MAC addresses, or disk UUIDs into `locezos` or a public garden repository. Encrypt secrets via `locezos veil seal` so only valid `.age` ciphertexts live under `hosts/<host>/secrets/` (`locezos lint --strict` / `verify` / `awaken` enforce this automatically).
- **Realm safety**: NEVER declare `[users.root]` in `host.toml`; sudoers rules are always `visudo -cf`-validated before `0440` install.
- **Preserve official binpkgs**: Do NOT add global `USE` flags in `core` mixins or `make.conf` unless genuinely needed across all packages—prefer per-package `package.use` so Gentoo signed binary packages stay cache-hot.
- **Kernel safety**: Never overwrite a live modified `/usr/src/linux/.config` unexpectedly (`bloom` only seeds when missing; use `gather kernel --running` to capture).
- **Zero-hack Python core**: Never add host-specific or hardware-specific `if/else` to `src/locezos/*.py`—use `profiles/presets.toml`, `profiles/hardware.toml`, `etc/*.tmpl`, `host.toml`, or `<garden>/plugins/<name>`.
