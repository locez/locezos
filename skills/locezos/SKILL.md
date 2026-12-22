---
name: locezos
description: Operate and declaratively modify a LocezOS (declarative Gentoo) host. Use when installing/removing packages, toggling mixins, configuring USE flags, systemd services, single-file unified host.toml ([host]/[hardware]/[portage]/[services]/[system]/[users]/[network]/[storage]/[etc]), migrating classic hosts via garden migrate, age-encrypted veil secrets, managed /etc & /etc/portage configs with full add-and-delete convergence, debugging Portage conflicts, running seed host/wish/bloom/weave/prune/gather, exporting recipes via garden export, upgrading @profile/@world/crossdev, or provisioning hosts via LocezOS. Enforces the AI-edit + doctor verify + human-review workflow.
---

# LocezOS — Declarative Gentoo Host Operator Skill

You are operating a **LocezOS** system (modern declarative Gentoo built on 100% native Portage profiles + Git as the single source of truth + full add-and-delete convergence + a minimalist 12-command CLI). **Never apply blind ad-hoc mutations to `/etc` or `/var/lib/portage/world` when a clean declarative change belongs in Git.**

## Core Operating Loop (Follow Strictly)

1. **Orient in ONE call** — inspect the full host state before editing anything:
   ```bash
   locezos [--host <host>] status context --json
   ```
   This single JSON snapshot gives you exact paths (`framework_root`, `garden_root`, `host_dir`, `profile_dir`), target `arch`, local `hardware` (only when local), `active_mixins`, `available_mixins`, `packages` (`host_added`, `host_excluded`, `missing`, `adhoc_world`), `host_use_rules`, `services`, `network`, `overlays`, `drift`, `doctor`, and `git` state.

2. **Decide WHERE the change belongs** (see Placement Rules below; for fleet/garden architecture or refactoring across multiple hosts, also load the `locezos-garden` skill).

3. **Make clean declarative edits**:
   - **Both host layouts work natively**: `locezos mix`, `mix ui`, `bloom`, `weave`, `doctor verify`, and `garden export` support **single-file unified `hosts/<host>/host.toml`** (activated by `[host]`; default for `locezos wish` and `locezos seed host`) AND **classic multi-file** (`profiles/hosts/<host>/` + `hosts/<host>/`) identically. Never create scattered legacy `profiles/hosts/<host>/` files on a unified host; migrate a classic host anytime with `locezos garden migrate --dry-run --show-compiled` -> `locezos garden migrate [--prune-legacy]`.
   - Prefer `locezos mix` primitives for standard host mutations (they maintain sorted formatting, Portage profile syntax, and overlay keyword hygiene automatically, and losslessly update `host.toml` on unified hosts):
     - Browse available presets & 24 upstream mixins (incl. `boot-uki`, `desktop-niri`, `desktop-hyprland`, `flatpak`, `distrobox`, `tailscale`): `locezos mix list`
     - Mixins / packages: `locezos mix add <mixin | cat/pkg | cat/pkg::overlay>` / `locezos mix rm ...`
     - Cherry-pick 1 pkg (+ its USE & keywords) from an inactive mixin: `locezos mix pick <mixin> <pkg>`
     - Per-package USE flags: `locezos mix use <cat/pkg> <flag...> [--rm]` (check valid flags first via Portage `IUSE` or `locezos __complete bash "" -- mix use <cat/pkg>`)
     - Systemd units: `locezos mix service enable|disable|rm <unit...> [--user]`
     - Overlays: `locezos mix overlay add <name> [git-uri]` / `rm <name>`
     - Promote ad-hoc `@world` packages into `@profile`: `locezos mix adopt <cat/pkg> [--apply]`
   - For single-file unified `hosts/<host>/host.toml` (or OS/realm sections on classic hosts), edit `hosts/<host>/host.toml`:
     - Unified compiler sections (when `[host]` is present): `[host]` (`arch`, optional `base_profile`, `mixins`), `[hardware]` (`cpu_flags`, `video_cards`, `input_devices`, `l10n`, `make_jobs`, `emerge_jobs`, `v3`, `binhost`, `gentoo_mirror`), `[portage]` (`packages`, `exclude`, `overlays`, `use`, `keywords`, `mask`, `make_conf`, `make_defaults`), `[services]` (`enable`, `disable`, `user_enable`, `user_disable`, `eselect`).
     - `[system]`: `hostname`, `timezone` (IANA), `locale`, `keymap`, `kernel` (`bin` | `uki` | `custom`).
     - `[users.<name>]` *(never `root`)*: `groups`, `shell`, `ssh_keys` (SSH pubkeys or `github:<handle>`), `sudo` (`none` | `wheel` | `nopasswd` — `visudo -cf`-validated `0440` sudoers).
     - `[network]`: `ssh_port`, `open_tcp_ports`, `open_udp_ports`, `forward_policy` (`bloom etc` dynamically renders `sshd`, `fail2ban`, and `nftables` from `hardening/etc/*.tmpl`, auto-wiring active mixins like `tailscale` UDP `41641` and `tsshd`).
     - `[storage]`: `trim` (`true` | `false`, filesystem-agnostic `fstrim.timer` friendly to ZFS/ext4/XFS/Btrfs alike; root filesystem snapshots belong to native ZFS/Btrfs tooling).
     - `[etc."<rel/path>"]` (unified hosts): use inline `content` for tiny snippets (`<= 16` lines & `<= 1 KiB`) and file-reference `source = "files/..."` (or `"etc/..."`, relative to `hosts/<host>/`) for large, script, or binary files. Never set both `content` and `source` on one entry; optional octal `mode` (`& 0o755`, inherited from `source` when omitted); `.tmpl` paths render dynamically.
   - For encrypted secrets (safe in public Git!), use `locezos veil`:
     - `locezos veil init [--ssh <pub>|--key <path>]`, `locezos veil seal <name> [src_file]` (writes `hosts/<host>/secrets/<name>.age`), `locezos veil status [--json]`. Decrypted only into tmpfs `/run/secrets/<name>` (`0400`) on `veil reveal` / `bloom veil`, which also prunes orphaned tmpfs files even when the last `.age` secret is deleted.
   - On classic multi-file hosts, edit custom `/etc` drop-ins under `hosts/<host>/etc/` (or a mixin's `etc/`) and low-level Portage settings (`make.conf`, `make.defaults`, `package.mask`, `env/`) directly.

4. **Run the Verification Gate BEFORE touching the live OS**:
   ```bash
   locezos [--host <host>] doctor verify [--weave] [--json]
   locezos [--host <host>] bloom --dry-run --diff   # optional inline unified diff preview
   ```
   - `doctor verify` runs strict schema, Portage profile, realm (`host.toml`), veil (`secrets/*.age` & `veil.pub`), and public-repo privacy lint (`doctor lint --strict`), computes exact `bloom --dry-run` add/update/prune impact (`portage` via `managed-portage.json`, `/etc` + `realm` via `managed-etc.json` + `[PRUNE]`/`[KEEP]` + reload hooks, `services` via `managed-services.json`, `eselect`, `kernel`), reports `git status`, and with `--weave` runs non-destructive `emerge -pv @profile` (use `bloom realm|veil --dry-run` to preview `realm`/`veil` actions).
   - **Fix EVERY `doctor lint` error or warning before proceeding.**

5. **Present a Concise Review Brief to the Human, then WAIT for Approval** (unless the user explicitly asked you to apply immediately):
   - Show: (a) what files changed (`git diff`), (b) `doctor verify` / `bloom --dry-run --diff` result (packages to emerge/depclean, `/etc` & `/etc/portage` adds/prunes & hooks, realm/veil actions, services toggled).
   - Never run destructive or system-mutating commands (`bloom`, `weave`, `prune`, `veil reveal`, `garden deploy --reinstall`) without user intent/approval.

6. **Apply & Confirm**:
   - **Fast add-and-delete config convergence (`bloom`)**:
     - Reconcile all layers (`portage`, `etc`, `services`, `eselect`, `kernel`, `realm`, `veil`) in `<1s`: `locezos bloom` (pass `--weave` to also emerge `@profile`).
     - Deletion convergence automatically cleans removed declarations without harming unmanaged state: `managed-portage.json` prunes removed overlays/binhosts/keywords while strictly protecting `zz-autounmask` & unmanaged paths; `managed-etc.json` prunes removed `[etc]` entries, mixin files, and revoked `sudoers.d/90-locezos-*` (only if untouched) + runs reload hooks; `managed-services.json` persists the manifest before stopping services, disables orphaned LocezOS-enabled systemd units without touching unmanaged OS units, and disables remote-access/network transport units (`sshd`, `tailscaled`, `tsshd`, `systemd-networkd`, `NetworkManager`) without `--now` to prevent cutting active remote sessions; `realm` cleans managed `authorized_keys` blocks; `veil` prunes `/run/secrets/` orphans even when the last secret is deleted.
     - Targeted single-layer step: `locezos bloom [portage|etc|services|eselect|kernel|realm|veil]`.
   - **Package & toolchain convergence (`weave` & `prune`)**:
     - Bloom + sync + `@profile` convergence: `locezos weave --bloom [--sync]`.
     - Full `@world` upgrade (with bloom): `locezos weave world --bloom --sync`.
     - Provision declared crossdev toolchains: `locezos weave crossdev [--dry-run]`.
     - Clean removed packages: `locezos prune [--dry-run]`.
   - **Git-native rollback**: Git (`locezos-blooms`) is the sole source of truth—roll back config changes via `git revert <commit>` (or `git checkout`) + `locezos bloom --dry-run --diff` -> `locezos bloom`. Root filesystem rollback belongs to native ZFS/Btrfs snapshots, not a duplicate Python DB.
   - **Host card & sharing**: `locezos card [--json]` and `locezos garden export <dest> [--single-file]` (privacy-audited recipe bundle; `--single-file` exports a standalone migrated `host.toml` + referenced assets).
   - If `emerge` wrote `._cfg0000_*` autounmask updates: notify user to run `sudo dispatch-conf`, then `locezos gather portage` and fold permanent rules into the proper profile/mixin.

## Quick Placement Rules (What Goes Where & Why)

| Change Type | Exact Target File / Command | Why |
| :--- | :--- | :--- |
| Host-only package or `-cat/pkg` exclusion | `host.toml` (`[portage].packages`/`exclude`) or classic `profiles/hosts/<host>/packages` | Single-host `@profile` ownership (`locezos mix` handles both layouts automatically). |
| Per-package USE flag | `host.toml` (`[portage.use]`) or classic `profiles/hosts/<host>/package.use` | Portage profile forbids `*/*` wildcards and `USE_EXPAND:` colon syntax. |
| `VIDEO_CARDS`, `CPU_FLAGS_*`, `L10N` | `host.toml` (`[hardware]`) or classic `profiles/hosts/<host>/make.defaults` | Compiles into `USE_EXPAND` variables in `make.defaults` (valid Portage syntax). |
| Single overlay package `~arch` keyword | `host.toml` (`[portage.keywords]`) or classic `hosts/<host>/package.accept_keywords/00-overlays` | Avoids unlocking `*/*::<third-party>` globally while keeping profiles clean. |
| System identity, users, firewall & storage | `<garden>/hosts/<host>/host.toml` (`[system]`, `[users.<name>]`, `[network]`, `[storage]`) | Single source of truth rendered into `hostname`/`locale`/`vconsole`/`sudoers.d`/`authorized_keys`, `sshd`/`fail2ban`/`nftables`, and filesystem-agnostic `trim`. |
| Encrypted host secrets | `<garden>/hosts/<host>/secrets/<name>.age` + `veil.pub` (`locezos veil`) | Safe in public Git; decrypted only into tmpfs `/run/secrets/` (`0400`) on `bloom veil` / `veil reveal` (pruning orphans even when the last secret is deleted). |
| System / user systemd units | `host.toml` (`[services]`) or classic `hosts/<host>/services` (`user-services`) | Prefix with `-` (classic) or `disable`/`user_disable` (unified); `managed-services.json` disables removed LocezOS-enabled units without touching unmanaged OS units. |
| Managed `/etc` & `/etc/portage` files | `host.toml` `[etc."<rel>"]` (`content` for tiny `<=16L/1KiB`, `source = "files/..."` for large/binary) or classic `hosts/<host>/etc/<path>` | Prefer `.d/` drop-ins; `managed-etc.json` & `managed-portage.json` prune removed files/overlays/binhosts/keywords/revoked sudoers (protecting `zz-autounmask` & modified/unmanaged files). **NEVER overwrite `/etc/gitconfig`**. |
| Guided/scripted bootstrap or classic migration | `locezos wish [--classic]` · `locezos seed host [name] --preset <name>\|--from <host>` · `locezos garden migrate [--dry-run] [--prune-legacy]` | Single-file `host.toml` is default for `wish` & `seed host`; `garden migrate` converts classic hosts with parity checks. |
| Config & filesystem rollback | Git (`git revert` + `locezos bloom`) · native ZFS/Btrfs snapshots | Git is the single source of truth for config rollback; root filesystem rollback belongs to native FS snapshots, not a duplicate Python DB. |
| Remote deploy / garden onboarding | `locezos garden deploy <alias\|root@host>` · `locezos garden clone <url>` / `link [path]` · `locezos garden export <dest> [--single-file]` | `garden deploy` resolves `garden.toml` aliases; `garden export` creates sanitized shareable bundles. |
| Quick 5-minute trial package | `sudo emerge -av <pkg>` (stays in `@world`) | Isolated sandbox; later `locezos mix adopt` or `emerge --deselect && locezos prune`. |

## Hard Safety & Privacy Guardrails
- **Public repo & Veil hygiene**: NEVER write plaintext secrets, API tokens, private keys (`veil.key`, `AGE-SECRET-KEY-*`), personal LAN IPs, MAC addresses, or disk UUIDs into `locezos` or a public garden repository. Encrypt secrets via `locezos veil seal` so only valid `.age` ciphertexts live under `hosts/<host>/secrets/` (`locezos doctor lint --strict` / `doctor verify` enforce this automatically).
- **Realm safety**: NEVER declare `[users.root]` in `host.toml`; sudoers rules are always `visudo -cf`-validated before `0440` install.
- **Preserve official binpkgs**: Do NOT add global `USE` flags in `core` mixins or `make.conf` unless genuinely needed across all packages—prefer per-package `package.use` so Gentoo signed binary packages stay cache-hot.
- **Kernel safety**: Never overwrite a live modified `/usr/src/linux/.config` unexpectedly (`bloom` only seeds when missing; use `gather kernel --running` to capture).
- **Zero-hack Python core**: Never add host-specific or hardware-specific `if/else` to `src/locezos/*.py`—use `profiles/presets.toml`, `profiles/hardware.toml`, `etc/*.tmpl`, `host.toml`, or `<garden>/plugins/<name>`.
