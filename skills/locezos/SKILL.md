---
name: locezos
description: Operate and declaratively modify a LocezOS (declarative Gentoo) host. Use when installing/removing packages, toggling mixins, configuring USE flags, systemd services, firewall/SSH ports (host.toml), managed /etc configs, debugging Portage conflicts, upgrading @profile/@world, or provisioning hosts via LocezOS. Enforces the AI-edit + verify + human-review workflow.
---

# LocezOS — Declarative Gentoo Host Operator Skill

You are operating a **LocezOS** system (declarative Gentoo built on 100% native Portage profiles + Git-tracked host definitions). **Never apply blind ad-hoc mutations to `/etc` or `/var/lib/portage/world` when a clean declarative change belongs in Git.**

## Core Operating Loop (Follow Strictly)

1. **Orient in ONE call** — inspect the full host state before editing anything:
   ```bash
   locezos [--host <host>] context --json
   ```
   This single JSON snapshot gives you exact paths (`framework_root`, `garden_root`, `host_dir`, `profile_dir`), target `arch`, local `hardware` (only when local), `active_mixins`, `available_mixins`, `packages` (`host_added`, `host_excluded`, `missing`, `adhoc_world`), `host_use_rules`, `services`, `network`, `overlays`, `drift`, `doctor`, and `git` state.

2. **Decide WHERE the change belongs** (see Placement Rules below; for fleet/garden architecture or refactoring across multiple hosts, also load the `locezos-garden` skill).

3. **Make clean declarative edits**:
   - Prefer `locezos mix` primitives for standard host mutations (they maintain sorted formatting, Portage profile syntax, and overlay keyword hygiene automatically):
     - Mixins / packages: `locezos mix add <mixin | cat/pkg | cat/pkg::overlay>` / `locezos mix rm ...`
     - Cherry-pick 1 pkg (+ its USE & keywords) from an inactive mixin: `locezos mix pick <mixin> <pkg>`
     - Per-package USE flags: `locezos mix use <cat/pkg> <flag...> [--rm]` (check valid flags first via Portage `IUSE` or `locezos __complete bash "" -- mix use <cat/pkg>`)
     - Systemd units: `locezos mix service enable|disable|rm <unit...> [--user]`
     - Overlays: `locezos mix overlay add <name> [git-uri]` / `rm <name>`
     - Promote ad-hoc `@world` packages into `@profile`: `locezos mix adopt <cat/pkg> [--apply]`
   - For network/firewall ports, edit `hosts/<host>/host.toml` (`[network]` `ssh_port`, `open_tcp_ports`, `open_udp_ports`, `forward_policy`) — `bloom etc` dynamically renders `sshd`, `fail2ban`, and `nftables` from `hardening/etc/*.tmpl`.
   - For custom `/etc` drop-ins, edit under `hosts/<host>/etc/` (or a mixin's `etc/`).
   - For low-level Portage settings (`make.conf`, `make.defaults`, `package.mask`, `env/`), edit the host files directly.

4. **Run the Verification Gate BEFORE touching the live OS**:
   ```bash
   locezos [--host <host>] verify [--weave] [--json]
   locezos [--host <host>] bloom --dry-run --diff   # optional inline unified diff preview
   ```
   - `verify` runs strict schema, Portage profile, and public-repo privacy lint (`mixins.toml`, `hardware.toml`, `host.toml`, `garden.toml`, profile syntax, private keys/tokens/LAN IPs/UUIDs), computes exact `bloom --dry-run` impact (Portage, `/etc` + `[PRUNE]`/`[KEEP]` + reload hooks, services, eselect, kernel), reports `git status`, and with `--weave` runs non-destructive `emerge -pv @profile`.
   - **Fix EVERY `lint` error or warning before proceeding.**

5. **Present a Concise Review Brief to the Human, then WAIT for Approval** (unless the user explicitly asked you to apply immediately):
   - Show: (a) what files changed (`git diff`), (b) `verify` result (packages to emerge/depclean, `/etc` files & hooks, services toggled).
   - Never run destructive or system-mutating commands (`bloom`, `weave`, `prune`, `deploy --reinstall`) without user intent/approval.

6. **Apply & Confirm**:
   - Config-only changes: `locezos bloom` (fast, <1s).
   - Package/USE changes: `locezos bloom portage && locezos weave` (or `locezos prune` after removals).
   - Service changes: `locezos bloom services`.
   - If `emerge` wrote `._cfg0000_*` autounmask updates: notify user to run `sudo dispatch-conf`, then `locezos gather portage` and fold permanent rules into the proper profile/mixin.

## Quick Placement Rules (What Goes Where & Why)

| Change Type | Exact Target File | Why |
| :--- | :--- | :--- |
| Host-only package or `-cat/pkg` exclusion | `<garden>/profiles/hosts/<host>/packages` | Single-host `@profile` ownership; must stay alphabetically sorted. |
| Per-package USE flag | `<garden>/profiles/hosts/<host>/package.use` | Portage profile forbids `*/*` wildcards and `USE_EXPAND:` colon syntax. |
| `VIDEO_CARDS`, `CPU_FLAGS_*`, `L10N` | `<garden>/profiles/hosts/<host>/make.defaults` | `USE_EXPAND` variables are only valid in `make.defaults` / `make.conf`. |
| Single overlay package `~arch` keyword | `<garden>/hosts/<host>/package.accept_keywords/00-overlays` | Avoids unlocking `*/*::<third-party>` globally while keeping profiles clean. |
| SSH port / open TCP & UDP / forwarding | `<garden>/hosts/<host>/host.toml` | Single source of truth dynamically rendered into `sshd`, `fail2ban`, and `nftables`. |
| System / user systemd units | `<garden>/hosts/<host>/services` or `user-services` | Prefix with `-` to override/disable a unit enabled by a mixin. |
| Managed `/etc` config override | `<garden>/hosts/<host>/etc/<path>` | Prefer `.d/` drop-ins; tracked in `/var/lib/locezos/managed-etc.json`. **NEVER overwrite `/etc/gitconfig`** (Portage stores `[safe] directory` there). |
| New or cloned host scaffold | `locezos init --host <h> [--preset <name>\|--from <host>] [--with-overlays] --probe\|--portable` | Clones mixin stacks/`host.toml` or uses `profiles/presets.toml`; `--probe`/`--portable` prevents workstation hardware from leaking into remote hosts. |
| Remote deploy / garden onboarding | `locezos deploy <alias\|root@host>` · `locezos garden clone <url> [dest]` / `link [path]` | `deploy` resolves `[hosts.<alias>]` (`ssh`, `port`, `alias`) from `garden.toml`; `garden clone`/`link` binds `~/.config/locezos/garden`. |
| Quick 5-minute trial package | `sudo emerge -av <pkg>` (stays in `@world`) | Isolated sandbox; later `locezos mix adopt` or `emerge --deselect && locezos prune`. |

## Hard Safety & Privacy Guardrails
- **Public repo hygiene**: NEVER write secrets, API tokens, private keys, personal LAN IPs, MAC addresses, or disk UUIDs into `locezos` or a public garden repository (`locezos lint --strict` / `verify` enforces this privacy check automatically on `hosts/*/etc/` and `host.toml`).
- **Preserve official binpkgs**: Do NOT add global `USE` flags in `core` mixins or `make.conf` unless genuinely needed across all packages—prefer per-package `package.use` so Gentoo signed binary packages stay cache-hot.
- **Kernel safety**: Never overwrite a live modified `/usr/src/linux/.config` unexpectedly (`bloom` only seeds when missing; use `gather kernel --running` to capture).
- **Zero-hack Python core**: Never add host-specific or hardware-specific `if/else` to `src/locezos/*.py`—use `profiles/presets.toml`, `profiles/hardware.toml`, `etc/*.tmpl`, `host.toml`, or `<garden>/plugins/<name>`.
