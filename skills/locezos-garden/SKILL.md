---
name: locezos-garden
description: Architect, curate, and maintain a LocezOS personal garden repository (multi-host Gentoo fleet) and upstream mixin boundaries on the Cordis Spatiotemporal Microkernel. Use when deciding what belongs in upstream locezos vs garden mixins vs host overrides, refactoring duplicated host configs into mixins, structuring single-file unified host.toml ([host]/[hardware]/[portage] incl. "local" overlays & crossdev/[services]/[system]/[users]/[network]/[storage]/[etc] incl. [etc."portage/..."]/[files."/..."] under /etc, /boot/loader, /usr/local) or migrating classic hosts via garden migrate, managing veil secrets, enforcing Git as single source of truth & reversible effects.json convergence, sharing recipes via garden export, auditing fleet health with garden doctor, folding zz-autounmask, or enforcing the 3-rule AI declarative contract and privacy rules.
---

# LocezOS Garden — Declarative Fleet Architect & Steward Skill

Use this skill when **designing, refactoring, or auditing** a LocezOS garden repository (e.g. `~/locezos-blooms` or any user's `<name>-blooms`), or deciding the exact boundary between upstream `locezos` (**30 acyclic modules**, powered by L2.5 `kernel.py` Cordis Spatiotemporal Microkernel [`arXiv:2608.25512`] with dual `PackageSeam` providers `PortageProvider` + Arch `PacmanProvider`: Revertible Effects [`FileEffect`/`BlockEffect`/`UnitEffect`/`SecretEffect`/`TreeSyncEffect`], Reactive Coeffects [`FiberContext` with `provides`/`inject`/`optional` + `EffectCollisionError`], Three-Role Seams [`fhs`/`pkg`/`init`/`firewall`/`realm`/`secrets`], and unified reversible `/var/lib/locezos/effects.json` ledger), personal garden mixins, and single-host configs.

## 0. The 3-Rule AI Declarative Contract (Zero-Mistake Garden Editing)

1. **Rule 1 — Semantic Intent → Semantic Section**: Express distro-agnostic OS intent in `[host]` (`arch`, `mixins`), `[hardware]` (`cpu_flags`, `video_cards`, `input_devices`, `make_jobs` — hardware flags auto-compiled with `"-* "` prefix), `[services]` (`enable`/`disable`/`user_enable`/`user_disable`), `[system]`, `[users.<name>]`, `[network]`, `[storage]`; put ALL Portage/Gentoo semantics (`base_profile`, `binhost`, `mirror`, `emerge_jobs`, `v3`, `l10n`, `packages`, `exclude`, `overlays` incl. `"auto"`/Git/Rsync URI/`"local"`, `crossdev`, `use`, `keywords`, `mask`, `make_conf`, `make_defaults`, `eselect`) in `[portage]` (or hoist shared intent to a mixin when used by 2+ hosts). Incremental non-`-*` appends (e.g. `INPUT_DEVICES = "wacom"`) belong in `[portage.make_defaults]` without duplicating `[hardware]` / `[portage].l10n` vars.
2. **Rule 2 — Any Config File → `[etc."..."]` or `[files."/..."]`**: Declare **any** per-host config file under `/etc`, `/etc/portage/{env,package.env,sets.conf,smart-live-rebuild.conf,patches,postsync.d,...}`, `/boot/loader`, or `/usr/local` in `[etc."..."]` (including `[etc."portage/..."]`) or `[files."/..."]` (`<= 16` lines & `<= 1 KiB` inline `content`, larger/binary/script files via host-relative `source`; `.tmpl` supported). **NEVER** leave untracked loose files outside `host.toml` on unified hosts, never collide with `[portage]`-compiled files, and never target `zz-autounmask` or `/etc/gitconfig`.
3. **Rule 3 — Close the Loop**: Always read `locezos status context --json` before editing, and always verify with `locezos doctor verify` + `locezos bloom --dry-run --diff` before asking the human to apply or push.

### Change → Section → Verify Decision Table

| Change | Target Section / Layer | Verify |
| :--- | :--- | :--- |
| Fleet-wide stack (2+ hosts) | `<garden>/profiles/mixins/<name>/` (or upstream `<locezos>/profiles/mixins/`) | `locezos --host <h> doctor verify` per host |
| Single-host semantic Portage intent | `hosts/<h>/host.toml` `[portage]` (`base_profile`, `binhost`, `mirror`, `emerge_jobs`, `v3`, `l10n`, `packages`, `exclude`, `use`, `keywords`, `mask`, `overlays` incl. `"local"`, `crossdev`, `make_conf`, `make_defaults`, `eselect`) | `locezos doctor verify --weave` |
| Hardware flags vs incremental appends | `[hardware]` (auto `"-* "`) vs `[portage.make_defaults]` (no `"-*"`, no dupes) | `locezos doctor verify` + `bloom portage --dry-run --diff` |
| Raw `/etc/portage/*` (`env/`, `package.env/`, `sets.conf`, `smart-live-rebuild.conf`, `patches/`, `postsync.d/`, …) | `[etc."portage/..."]` or `[files."/etc/portage/..."]` (`content` ≤16L or `source`; owner-collision checked; never `zz-autounmask`) | `locezos doctor verify` + `bloom portage --dry-run --diff` |
| Host `/etc/*` or extra FHS (`/boot/loader/*`, `/usr/local/*`) | `[etc."<rel>"]` or `[files."/<abs>"]` (`content` ≤16L or `source`; `.tmpl` supported; allowlist roots only) | `locezos doctor verify` + `bloom etc --dry-run --diff` |
| Services, realm, network, TRIM | `[services]`, `[system]`, `[users.<name>]`, `[network]`, `[storage]` | `locezos doctor verify` + `bloom --dry-run --diff` |
| Encrypted secrets | `locezos veil seal <name>` (`hosts/<h>/secrets/<name>.age` + `veil.pub`) | `locezos doctor verify` + `locezos veil status` |
| Classic host consolidation | `locezos garden migrate --dry-run --show-compiled` → `--prune-legacy` | `locezos doctor verify` + `bloom --dry-run --diff` |

## 1. The Five-Layer Placement Decision Tree (What Goes Where, and WHY)

Whenever you add, move, or refactor a package, USE flag, `/etc` file, service, secret, or hardware rule, walk this decision tree from top to bottom and stop at the **first** layer that matches:

### Layer 1 — Upstream `locezos` Mixin (`<locezos>/profiles/mixins/<domain>/`)
- **Put it here when**: The capability is **generic and reusable for any LocezOS user** (24 upstream mixins, e.g. `mortis`, `boot-uki`, `hardening`, `zram`, `containers`, `distrobox`, `tailscale`, `flatpak`, `desktop-plasma`, `desktop-niri`, `desktop-hyprland`, `gaming`), with zero personal preference baked in.
- **Strict rules & WHY**:
  - `core` and `desktop` tiers MUST stay **100% pure `::gentoo`** (no third-party overlays) so any fresh Gentoo install works out of the box without extra repos (`extra` tier mixins like `desktop-niri` (`+guru`) and `desktop-hyprland` (`+hyproverlay`) explicitly declare their overlays).
  - `core` mixins MUST stay **`binpkg_friendly = true`**: avoid global `USE` flags in `make.defaults` because global USE changes invalidate official Gentoo binary package hashes and trigger slow source rebuilds on small VPSes.
  - Every upstream mixin directory MUST be registered in `profiles/mixins.toml` (`tier`, `arches`, `overlays`, `binpkg_friendly`, `services`, `summary`, plus optional `open_tcp`, `open_udp`, `forward_policy`—e.g. `tailscale` declares `open_udp = [41641]`, `containers` declares `forward_policy = "accept"`).
  - Cross-module `/etc` configs that depend on host ports or sibling mixins belong as `etc/*.tmpl` (e.g. `hardening/etc/nftables.conf.tmpl`), never duplicated per host.

### Layer 2 — Garden Mixin Override (`<garden>/profiles/mixins/<same-name>/` with `parent: locezos:mixins/<same-name>`)
- **Put it here when**: You want to **customize an upstream domain with your personal taste across your own fleet** (e.g., adding Ghostty + Chrome + YubiKey to your `desktop-plasma` or `desktop-niri`, adding LXGW WenKai font to your `cjk`, adding `yadm` to your `tools`).
- **WHY**: Keeps upstream `locezos` clean and generic so `locezos garden update` (`git pull --ff-only`) NEVER has merge conflicts, while every host in your garden automatically inherits your personal baseline.
- Register extra metadata (especially `overlays` or `summary`) in `<garden>/profiles/mixins.toml` so `locezos mix list`, `locezos wish`, and `locezos mix add --with-overlays` stay accurate.

### Layer 3 — Garden Custom Mixin & Presets (`<garden>/profiles/mixins/<custom>/` & `<garden>/profiles/presets.toml`)
- **Put it here when**: A personal/organizational stack is **shared by 2 or more hosts** in your garden (e.g., `homelab`, `k8s-node`, `work-vpn`, `media-server`) and does not belong upstream.
- **Custom presets**: Define or override named mixin bundles in `<garden>/profiles/presets.toml` (merged with the 6 upstream presets: `server`, `desktop`, `desktop-niri`, `desktop-hyprland`, `workstation`, `minimal`) so any machine can bootstrap via `locezos wish`, `locezos seed host --preset <name> [--with-overlays]`, `src/locezos/scripts/bootstrap.sh --preset <name>`, or `locezos seed host --from <existing-host>`.
- **Rule of Two**: If you see the same 3+ packages, services, or `/etc` drop-ins copy-pasted across two `hosts/<h>/` directories, extract them into a garden custom mixin and reference it from both hosts!

### Layer 4 — Garden Shared Defaults (`<garden>/hosts/common/`)
- **Put it here when**: A non-Portage-profile file applies to **every single host** in your garden regardless of mixins—specifically shared `repos.conf/*.conf` (e.g. a private/personal overlay declaration) or fleet-wide `/etc` drop-ins (`hosts/common/etc/`).
- **WHY**: Remember the 4-layer `/etc` merge priority:
  `framework common/etc` → `active mixins/etc` → `garden common/etc` → `host/etc` (last wins).

### Layer 5 — Single-Host Config (`<garden>/hosts/<host>/host.toml` or classic `profiles/hosts/<host>/` + `hosts/<host>/`)
- **Put it here when**: The setting is **strictly specific to ONE physical machine or VPS**:
  - **Single-file unified `hosts/<host>/host.toml` (recommended modern default via `locezos wish` / `locezos seed host`)**: presence of `[host]` compiles deterministically into native Portage profiles + `/etc/portage/` in ephemeral staging at `bloom` time (zero generated clutter in Git; `locezos mix`, `mix ui`, `bloom`, `weave`, `doctor lint`, and `garden export` all work natively—never create stray legacy `profiles/hosts/<host>/` or loose untracked Portage/etc files on a unified host!):
    - `[host]` (`arch`, `mixins`), `[hardware]` (distro-agnostic hardware specs: `cpu_flags`, `video_cards`, `input_devices` auto-compile with `"-* "` prefix; `make_jobs`), `[portage]` (ALL Gentoo/Portage semantics: `base_profile`, `binhost`, `mirror`, `emerge_jobs`, `v3`, `l10n`, `packages`, `exclude`, `overlays` supporting `"auto"`, Git/Rsync URIs, and `"local"` -> `/var/db/repos/<ov>`, `crossdev` toolchain args read by `weave crossdev`, `use`, `keywords`, `mask`, `make_conf`, `make_defaults`, `eselect`; incremental overrides without `"-*"` like `INPUT_DEVICES = "wacom"` stay in `[portage.make_defaults]` while duplicating `[hardware]` / `[portage].l10n` vars warns in lint), `[services]` (pure systemd: `enable`, `disable`, `user_enable`, `user_disable`).
    - `[system]` (`hostname`, `timezone`, `locale`, `keymap`, `kernel` in `bin|uki|custom`), `[users.<name>]` (non-`root`: `groups`, `shell`, `ssh_keys` incl. `github:<handle>`, `sudo` in `none|wheel|nopasswd`), `[network]` (`ssh_port`, `open_tcp_ports`, `open_udp_ports`, `forward_policy`—avoid duplicating `nftables.conf` / `10-sshd.local` / `90-locezos-hardening.conf` unless you need custom raw rules), `[storage]` (filesystem-agnostic `trim = true|false`, friendly to ZFS/ext4/XFS/Btrfs alike).
    - `[etc."<rel>"]` (including `[etc."portage/..."]` for raw non-colliding Portage files) & `[files."/<abs>"]` (safe allowlist roots `/etc`, `/boot/loader`, `/usr/local`): inline tiny UTF-8 snippets (`<= 16` lines & `<= 1 KiB`) via `content`; reference large, script, or binary files via host-relative `source` (strictly contained, mutually exclusive with `content`, optional octal `mode & 0o755`, `.tmpl` supported, automatic owner-collision check against `[portage]`-compiled files and cross-table duplicates, `zz-autounmask` protected, full reversible GC via `/var/lib/locezos/effects.json`).
  - **Classic multi-file layout** (100% supported; opt in via `locezos wish --classic` / `locezos seed host --classic`, or consolidate anytime with `locezos garden migrate [--dry-run] [--show-compiled] [--prune-legacy]`): `profiles/hosts/<host>/` (`parent`, `make.defaults`, sorted `packages`, `package.use`, `package.mask`) + `hosts/<host>/` (`make.conf`, `repos.conf/`, `binrepos.conf/`, `services`/`user-services`, `eselect`, `etc/`, and `[system]`/`[users]`/`[network]`/`[storage]` in `host.toml`).
  - **Shared per-host assets (both layouts)**: `hosts/<host>/veil.pub` & `hosts/<host>/secrets/*.age` (`locezos veil`, decrypted only to tmpfs `/run/secrets/` `0400`, with orphan pruning even when the last secret is deleted), optional `hosts/<host>/kernel/config`, and any `source`-referenced files under `hosts/<host>/`.
  - **Git as Single Source of Truth**: Your garden Git history is the sole source of truth for configuration rollback (`git revert` + `locezos bloom`), while root filesystem rollback belongs to native ZFS/Btrfs snapshots.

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
| `hosts/<h>/host.toml` | Unified `[host]`, `[hardware]` (auto `"-* "`), `[portage]` (incl. `"local"` overlays & `crossdev`), `[services]`, `[etc]` (incl. `[etc."portage/..."]`), `[files."/..."]` (`/etc`, `/boot/loader`, `/usr/local`; `content` XOR `source`), plus `[system]`, `[users.<name>]`, `[network]`, `[storage]` | Never set both `content` & `source`, escape `hosts/<h>/`, target disallowed FHS roots or `zz-autounmask`, collide with `[portage]`-compiled files, duplicate `[hardware]` vars in `[portage.make_defaults]`, put `*/*` in `[portage.use]`, manage `[users.root]`, or commit secrets/LAN IPs. |
| `hosts/<h>/veil.pub` & `hosts/<h>/secrets/*.age` | Public `age1...`/`ssh-...` recipients & valid `age` ciphertexts (`locezos veil`) | Never commit `veil.key`, `AGE-SECRET-KEY-*`, non-`.age` files, symlinks, or subdirectories under `secrets/`. |
| `profiles/presets.toml` | Named host presets (`mixins = [...]`, `summary = "..."`) for `wish`, `seed host --preset` & `mix list` | Never hardcode presets in Python; gardens may add or override presets in `<garden>/profiles/presets.toml`. |
| `profiles/hardware.toml` | Declarative hardware auto-tuning rules (`when`, `mixins`, `packages`, `package_use`, `services`, `note`) | Never hardcode hardware `if/else` in Python; gardens may override/extend rules in `<garden>/profiles/hardware.toml`. |
| `<garden>/garden.toml` | Optional `[hosts.<name>]` (`ssh`, `port`, `alias`, `local`) for `locezos garden` & `locezos garden deploy <alias>` | Never commit credentials or sensitive internal IPs if the garden repo is public. |
| Managed `/etc`, `/etc/portage`, `/boot/loader`, `/usr/local` & systemd units | Non-intrusive `.d/` drop-ins & clean declarations with full reversible add-and-delete convergence (`/var/lib/locezos/effects.json`, `managed-etc.json`, `managed-portage.json`, `managed-services.json`, `authorized_keys` managed blocks) | **NEVER** manage `/etc/gitconfig` (use `/etc/locezos/gitconfig` + `/etc/skel/.gitconfig`) or `zz-autounmask`. Removed files/overlays/binhosts/keywords/revoked `sudoers.d/90-locezos-*`/orphaned units are auto-pruned safely while protecting `zz-autounmask`, hand-edited files (`KEEP_MODIFIED`), and unmanaged OS state. |

---

## 3. Garden Maintenance & Hygiene Rituals

Run these checks periodically or whenever reorganizing a garden:

1. **Fleet-wide health & drift audit**:
   ```bash
   locezos garden status
   locezos garden doctor --strict
   locezos veil status                 # verify encrypted secrets, recipients & tmpfs orphans
   locezos doctor verify --json
   locezos bloom --dry-run --diff      # preview exact add/update/prune diff & hooks before applying
   ```
   *(On a new machine, onboard an existing shared garden via `locezos garden clone <git-url> [dest]`, `locezos garden link [path]`, or bare-metal `sh src/locezos/scripts/bootstrap.sh --garden <git-url> --host <name>`.)*
2. **Migrate classic hosts & share host recipes safely**:
   - Consolidate classic multi-file hosts into single-file `host.toml` anytime with `locezos garden migrate --dry-run --show-compiled` then `locezos garden migrate --prune-legacy` (smartly inlines `<= 16L & <= 1 KiB` `/etc` & loose Portage snippets via `content`, keeps larger/binary files as `source` references, distills `crossdev.targets`, `"local"` overlays, and incremental `make.defaults`, and preserves referenced assets, `veil.pub`, `secrets/`, `kernel/`, and `zz-autounmask`).
   - Showcase a host with `locezos card`, or share a single host publicly with `locezos garden export <dir|.tar.gz> [--single-file]` (automatically strips `secrets/`, `*.age`, private keys & raw SSH pubkeys, scans `host.toml` + `[etc]`/`[files]` `source` files, and with `--single-file` exports a standalone migrated `host.toml` + assets).
3. **Prune stale keywords, ad-hoc `@world` drift & verify deletion convergence**:
   - Because Git is the single source of truth, removing an overlay, `[etc]` file, sudoers grant, systemd unit, SSH key, or `.age` secret in Git and running `locezos bloom` cleanly prunes the live system state (and config rollback is simply `git revert` + `locezos bloom`; root FS rollback belongs to native ZFS/Btrfs snapshots).
   - Check `locezos status` for `adhoc` `@world` entries (`locezos mix adopt` or `emerge --deselect && locezos prune`).
   - Run `eix-test-obsolete` periodically to remove `~arch` keywords for packages that have stabilized in `::gentoo`.
4. **Fold `zz-autounmask` cleanly**:
   - Inspect `hosts/<host>/package.{use,accept_keywords}/zz-autounmask`.
   - Move permanent rules to the owning mixin (`profiles/mixins/<m>/`) or host profile (`profiles/hosts/<h>/`) with a `# reason` comment, then leave `zz-autounmask` as just its header comment.
5. **Deduplicate across hosts**:
   - Audit `profiles/hosts/*/packages` and `hosts/*/services`: when 2+ hosts carry the same package/service/config group, hoist it into `<garden>/profiles/mixins/<name>/` and verify with `locezos doctor verify`.
6. **Public Privacy & Veil Audit (before every commit & push)**:
   - Run `locezos doctor lint --strict` (automatically scans `hosts/*/etc/`, `host.toml`, and `[etc]`/`[files]` `source` files for private keys, secret tokens, RFC1918 LAN IPs, and UUIDs, enforces safe FHS allowlist roots, owner-collision checks, and `[hardware]` single-source-of-truth warnings, and verifies `hosts/*/veil.pub` + `hosts/*/secrets/*.age` contain zero plaintext leaks) and review `git diff` on the garden repo before pushing.
7. **Always end with `locezos doctor verify` / `bloom --dry-run --diff` + Human Review**:
   - After any garden refactor, run `locezos --host <h> doctor verify` for every affected host (and `locezos doctor lint --strict`), present `git diff --stat` + impact summary, and wait for human confirmation before running `locezos bloom` / `locezos weave` or pushing.
