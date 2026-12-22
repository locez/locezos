# AGENTS.md — LocezOS Declarative Gentoo Playbook

This repository (`locez/locezos`, **public**) is the upstream declarative Gentoo distro engine: reusable Portage Profile Mixins (`profiles/mixins/`, supporting `packages`, `package.use`, `make.defaults`, `services`, and `etc/`), shared defaults (`hosts/common/`), and the zero-dependency Python 3 CLI (`bin/locezos` + `src/locezos/`). Personal host definitions live in a separate garden repository (e.g. [`locez/locezos-blooms`](https://github.com/locez/locezos-blooms), bound via `~/.config/locezos/garden`, `LOCEZOS_GARDEN`, or `--garden <path>`), while single-repo mode (`locezos init` directly inside `locezos`) remains supported out of the box.

## Public Repository Privacy Rule
- **NEVER** commit plaintext secrets, credentials, private keys (`veil.key`, `id_*`, `AGE-SECRET-KEY-*`), tokens, LAN IPs, MAC addresses, or disk UUIDs.
- Only commit public-safe configs under `hosts/{common,<host>}/etc/`, public recipients in `hosts/<host>/veil.pub`, and valid `age`-encrypted ciphertexts in `hosts/<host>/secrets/*.age` (managed by `locezos veil`).
- `locezos lint --strict` (and `verify` / `awaken`) runs an automatic privacy guard scanning `hosts/*/etc/` and `host.toml` for private keys, secret tokens, RFC1918 LAN IPs, and UUIDs, and audits `hosts/*/veil.pub` and `hosts/*/secrets/` to reject non-`.age` files, invalid ciphertexts, symlinks, subdirectories, or private key material (skipping valid `.age` ciphertexts in the regex scan).

## Where Things Belong
- **`src/locezos/`**: Zero-dependency Python 3 package (~6,000 LOC across 28 acyclic modules: `__init__`, `__main__`, `config`, `context`, `ui`, `system`, `hardware`, `portage`, `mixins`, `realm`, `veil`, `layers`, `packages`, `mix_ops`, `draft`, `mix_tui`, `mix`, `ai`, `doctor`, `fleet`, `init_host`, `wish`, `deploy`, `chrono`, `amber`, `plugins`, `completions`, `cli`) with external `templates/`, standalone POSIX `scripts/*.sh` (including bare-metal/LiveCD/Stage3 & SSH `bootstrap.sh`), built-in Agent Skills (`skills/locezos/` & `skills/locezos-garden/`), and 64 formal invariant specs (`docs/INVARIANTS.md`).
  - **Frozen Core Engine & Unidirectional DAG Rule**: Keep the Python engine thin, generic, data-driven, and strictly acyclic (zero circular imports, zero function-local relative imports, zero cross-module `_private` calls, enforced by AST test). Multi-shell completions (Fish/Zsh/Bash) share one fast zero-heavy-import Python engine (`locezos __complete`), and all CLI subcommands dispatch lazily in `cli.py`. Add new features via data (`profiles/mixins/`, `profiles/mixins.toml`, `profiles/presets.toml`, `profiles/hardware.toml`, `etc/*.tmpl`, `hosts/<host>/host.toml`) or standalone `<garden>/plugins/<name>` scripts rather than adding domain-specific `if/else` logic to Python.
- **`profiles/mixins/<domain>/`, `profiles/mixins.toml`, `profiles/presets.toml` & `profiles/hardware.toml`**: First-class feature modules (**24 upstream mixins**: 12 `core` & 4 `desktop` pure `::gentoo`, plus 8 `extra` explicitly declaring required overlays in `profiles/mixins.toml`, including `boot-uki`, `distrobox`, `tailscale`, `flatpak`, `desktop-niri`, `desktop-hyprland`).
  - Mixins may ship static `etc/` files, parameterized `etc/*.tmpl` files (rendered dynamically by `locezos bloom` from `hosts/<host>/host.toml` + active mixins' `open_tcp`/`open_udp`/`forward_policy` metadata, e.g. `tailscale` auto-opens UDP `41641`), and `services` / `user-services` alongside Portage files.
  - `locezos bloom etc` tracks owned files in `/var/lib/locezos/managed-etc.json` and automatically prunes orphaned files when a mixin is removed (only if untouched on disk; never modifies unmanaged `/etc` files).
  - **6 upstream host presets** (`server`, `desktop`, `desktop-niri`, `desktop-hyprland`, `workstation`, `minimal`) are defined declaratively in `profiles/presets.toml` (extensible/overridable via `<garden>/profiles/presets.toml`), and hardware auto-tuning during `locezos init`/`wish` is driven declaratively by `profiles/hardware.toml` (extensible/overridable via `<garden>/profiles/hardware.toml`).
  - Keep `packages` alphabetically sorted, avoid global `USE` flags in core mixins (maximize `binpkg` hits), and document every `package.accept_keywords` entry with a `#` comment.
  - Every upstream mixin directory must be registered in `profiles/mixins.toml` (`tier`, `arches`, `overlays`, `binpkg_friendly`, `services`, `summary`).
- **`profiles/hosts/<host>/` & `hosts/<host>/`** (in your garden repository, e.g. `~/locezos-blooms`, or locally in single-repo mode):
  - Host profile entrypoints (`parent` composes Gentoo base profile + `locezos:mixins/<domain>` cross-repo, or `../../mixins/<domain>` in single-repo mode; hardware `make.defaults`; host-only `packages` / `package.use` / `package.mask`; exclude inherited packages via `-cat/pkg`).
  - Full-stack `hosts/<host>/host.toml`: `[system]` (`hostname`, `timezone`, `locale`, `keymap`, `kernel` in `bin|uki|custom`), `[users.<name>]` (non-`root`: `groups`, `shell`, `ssh_keys` incl. `github:<handle>`, `sudo` in `none|wheel|nopasswd` installed `0440` after `visudo -cf`), `[network]` (`ssh_port`, `open_tcp_ports`, `open_udp_ports`, `forward_policy`), and `[storage]` (`trim`, `btrfs_snapshots` in `none|auto|btrfs|snapper`).
  - Optional `hosts/<host>/veil.pub` (public age/SSH recipients) & `hosts/<host>/secrets/*.age` (ciphertext secrets decrypted to `/run/secrets/` `0400` by `locezos veil reveal` / `bloom veil` / `awaken`), plus garden-root `locezos.lock` (`locezos amber`).
  - Thin `/etc/portage/` overrides (`make.conf`, `repos.conf/`, optional `binrepos.conf/`, `env/`, `package.env/`, `package.accept_keywords/00-overlays`, `zz-autounmask`), whitelisted `/etc/` files under `etc/` (preserve `+x` bit), `services` / `user-services` (prefix with `-` to disable), `eselect`, `crossdev.targets`, and optional tracked `kernel/config`.
- **`hosts/common/`** (in `locezos`; optionally extended/overridden by `<garden>/hosts/common/`):
  - Shared `repos.conf/` and whitelisted `/etc/` files (`fish/conf.d/60-locezos-shell.fish`, `fish/completions/locezos.fish`, `gnupg/pinentry-auto`, `sysctl.d/99-bbr.conf`, locale defaults).

## Portage Profile Syntax Constraints (Important)
- Profile `package.use` and `package.accept_keywords` do **NOT** allow `*/*` wildcards or `USE_EXPAND:` colon syntax.
  - Set `USE_EXPAND` (`VIDEO_CARDS`, `CPU_FLAGS_*`, `L10N`, etc.) in `make.defaults` (use `-*` first to reset Gentoo defaults).
  - Keep overlay-wide wildcards (e.g. `*/*::locez ~amd64`) in `hosts/<host>/package.accept_keywords/00-overlays`.
- Profile `packages` must be a single file (not a directory).

## Standard Declarative Workflow
0. **Bootstrap a new garden / machine / VPS**:
   - New personal garden repo: `locezos seed [~/my-blooms]` (creates Portage garden repo with `masters = gentoo locezos`, custom `profiles/mixins/` dir, `repos.conf`, `Makefile`, `git init`, and binds `~/.config/locezos/garden`).
   - Share or reuse an existing garden: `locezos garden clone <git-url> [dest]` (clones & binds `~/.config/locezos/garden`) or `locezos garden link [path]`.
   - Custom garden mixins & presets: place new or overriding mixins in `<garden>/profiles/mixins/<name>/` (optionally with `parent` referencing `locezos:mixins/<upstream>`) and custom presets in `<garden>/profiles/presets.toml`; `locezos wish`, `locezos init`, and `locezos mixins` discover and prioritize them automatically.
   - Guided interactive host creation: `locezos wish [host] [--preset <name>] [--arch auto|amd64|arm64] [--portable] [--binhost official|ustc|tuna] [--with-overlays] [--non-interactive] [--force]` (4-step zero-dep curses wizard probing hardware, picking preset/petals, configuring `[system]`/`[users]`/`[network]`, previewing & casting `profiles/hosts/<host>/` + `hosts/<host>/host.toml`).
   - Scripted local init / clone: `locezos init --preset <name> [--binhost official|ustc|tuna] [--no-binpkg] [--with-overlays]` or `locezos init --from <existing-host>` (auto-probes local `/proc` & `/sys` hardware; pass `--probe` on livecd/target or `--portable` for offline generic scaffolding; inspect anytime with `locezos probe`).
   - Bare-metal / LiveCD / Stage3 POSIX bootstrap: `sh src/locezos/scripts/bootstrap.sh [--garden <url>] [--host <name>] [--preset <name>] [--dir <path>] [--dry-run] [--no-awaken]`.
   - Remote over SSH (from Debian/Ubuntu/Gentoo): `locezos deploy <host-alias | root@host> [--preset server] [--reinstall] [--name <alias>]` (automatically resolves `<host-alias>` SSH target, port, and alias from `<garden>/garden.toml` when defined).
1. **Compose mixins, packages, overlays, USE flags, services & secrets**:
   - Interactive/declarative host composition via `locezos mix` (pass `-a/--apply` to immediately bloom + weave/prune/sync):
     - `locezos mix` (`show`) / `mix inspect <mixin>`: inspect host composition or any mixin's packages, USE rules, services & `/etc` files.
     - `locezos mix ui [section|mixin]` / `mix search <query> [--pick]`: zero-dep full-screen `curses` Mix Studio TUI (transactional draft + review/save/discard across Mixins/Packages/USE/Services (system & `--user`)/Network (`host.toml`)/Overlays) & fast `eix` search with mixin badges.
     - `locezos mix add <mixin | cat/pkg | cat/pkg::overlay ...> [--with-overlays] [-a]`: add whole mixin(s) (arch-validated), single package(s), or overlay package(s) with single-package keyword (`cat/pkg::<overlay> ~<arch>` in `00-overlays`).
     - `locezos mix pick <mixin> <pkg...> [--with-overlays] [-a]`: cherry-pick package(s) plus matching `package.use` / `package.accept_keywords` rules.
     - `locezos mix use <cat/pkg> <flag...> [--rm] [-a]` & `locezos mix service <enable|disable|rm> <unit...> [--user] [-a]`: declaratively manage host USE flags and systemd units.
     - `locezos mix adopt [pkg...] [--all] [-a]`: promote ad-hoc `/var/lib/portage/world` trial packages into `profiles/hosts/<host>/packages` and deselect from `@world`.
     - `locezos mix overlay add <name> [git-uri] [--all-keywords] [-a]` / `rm <name> [-a]`: manage custom overlays in `hosts/<host>/repos.conf/` (auto-resolves Gentoo's `repositories.xml` when URI omitted).
   - Declarative `age`-encrypted secrets via `locezos veil`:
     - `locezos veil init [--ssh <pub>|--key <path>] [--force]` (writes `hosts/<host>/veil.pub` and optional `0600` `/etc/locezos/veil.key`).
     - `locezos veil seal <name> [src_file] [--recipient <r>]` (encrypts into `hosts/<host>/secrets/<name>.age`).
     - `locezos veil reveal [name] [--out-dir /run/secrets] [--key <path>] [--dry-run]` (decrypts atomically into `0700` dir / `0400` files & prunes orphans) and `locezos veil status [--json]`.
   - Or edit shared `profiles/mixins/<domain>/packages` directly for fleet-wide changes.
2. **Unified convergence (`awaken`), immutable generations (`rings`) & rollback (`rewind`)**:
   - Preview full Terraform-style plan + preflight lint without touching disk: `locezos awaken --dry-run [--json]`.
   - Converge all layers (`portage`, `etc`, `services`, `eselect`, `kernel`, `realm`, `veil`) + weave `@profile` (or `--world` / `--bloom-only`) + optional Btrfs/Snapper snapshot + record an immutable **Ring** under `/var/lib/locezos/rings/`: `locezos awaken [--bloom-only] [--world] [--sync] [--note <msg>] [-y] [--json]`.
   - Inspect, diff & garbage-collect generations: `locezos rings [list | diff [a [b]] | prune [--keep 10] [--dry-run]] [--json]`.
   - Atomically roll back managed `/etc` files (SHA-256 blob verified, preserving hand-edited/unmanaged files, running safe reload hooks): `locezos rewind [id] [--dry-run] [-y] [--json]`.
   - Or run fine-grained steps directly: `locezos bloom [portage|etc|services|eselect|kernel|realm|veil] [--dry-run] [--diff]` and `locezos weave [profile|world] [--sync] [--dry-run]`.
3. **Reproducibility (`amber`), shareable recipes (`bouquet`), health checks, AI workflow & multi-host fleet**:
   - `locezos amber [lock | check [--strict] | sync [--dry-run] [--force]] [--file <path>] [--json]`: freeze/verify/checkout `locezos.lock` (framework rev, garden rev, `::gentoo` timestamp, overlay revs, deterministic SHA-256 host recipe digests).
   - `locezos bouquet [--export <dir|file.tar.gz>] [--no-lock] [--json]`: render poetic host card or export a sanitized, privacy-audited shareable host recipe bundle (strips `secrets/`, `*.age`, private keys, raw SSH pubkeys).
   - `locezos context --json`: single-shot structured host + garden + hardware + drift + placement-rules snapshot for AI agents.
   - `locezos verify [--weave] [--json]`: unified pre-approval verification gate (strict schema/profile/realm/veil/privacy lint, `bloom --dry-run` impact & hooks, git status, optional `emerge -pv @profile`).
   - `make install`: installs CLI, Fish/Bash/Zsh completions, and automatically links the `locezos` & `locezos-garden` skills into `~/.agents/skills` (cross-agent standard) plus detected agent dirs (`~/.claude`, `~/.codex`, `~/.cursor`, `~/.config/opencode`, `~/.config/merry`, `~/.gemini`; `make install-skills` defaults to `~/.agents/skills`).
   - `locezos doctor [--json] [--strict]`: checks `/etc` `._cfg0000_*`, unread `eselect news`, `@preserved-rebuild`, `binpkg` GPG trust, `zz-autounmask` drift, failed systemd units, strict lint, and git sync state.
   - `locezos update [--no-bloom] [--dry-run]`: pulls `locezos` + `garden` (`--ff-only`) and blooms configs.
   - `locezos garden [status|doctor|bloom|update|clone|link] [--hosts h1,h2] [--json] [--strict]`: parallel SSH fleet orchestration, health checks & one-command garden sharing using optional `<garden>/garden.toml` (falls back to `<garden>/hosts/*`).
   - `locezos card --json` & `locezos status --json`: machine-readable host snapshots.
4. **Remove a package or mixin**:
   - Run `locezos mix rm <mixin | cat/pkg ...> [-a]` (deletes host packages or automatically writes `-cat/pkg` to exclude inherited mixin packages, and cleans single-package `00-overlays` keywords).
   - Run `locezos prune --dry-run`, then `locezos prune` (deselects any redundant `/var/lib/portage/world` overlap and runs interactive `emerge -a --depclean`).
5. **Full system upgrade**:
   - `locezos awaken --world --sync` (records a new Ring) or `locezos weave world --sync`.
6. **Ad-hoc trial packages**:
   - Direct `sudo emerge -av <pkg>` lands in `/var/lib/portage/world` (the temporary sandbox) and shows up in `locezos status`. Either promote it with `locezos mix adopt <pkg> --apply`, or `emerge --deselect <pkg> && locezos prune`.
7. **Config-only changes (`/etc`, `realm`, `veil`, systemd units, `eselect`, kernel `.config`)**:
   - Fast (<1s) reconciliation: `locezos bloom` (or `locezos awaken --bloom-only` to also record a Ring; preview inline diffs with `locezos bloom --dry-run --diff` / `make bloom-diff`).
   - Capture live updates back into the repo: `locezos gather [all|portage|kernel]` (`--running` reads `/proc/config.gz`).
   - `locezos bloom` never overwrites an existing modified `/usr/src/linux/.config` (only auto-seeds when missing); explicit `locezos bloom kernel` deploys it.
8. **Before committing**:
   - If you changed CLI commands/flags in `src/locezos/cli.py` or `src/locezos/completions.py`, regenerate completions (`make completions`).
   - Run unit, property & formal invariant tests (`make test`, including `docs/INVARIANTS.md` coverage, completion drift check, `fish -n`, and `sh -n` on all `src/locezos/scripts/*.sh`), strict profile & privacy lint (`make lint`), optional perf benchmarks (`make bench`), `locezos doctor`, and review `git diff --stat`.
