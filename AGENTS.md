# AGENTS.md — LocezOS Declarative Gentoo Playbook

This repository (`locez/locezos`, **public**) is the upstream declarative Gentoo distro engine: reusable Portage Profile Mixins (`profiles/mixins/`, supporting `packages`, `package.use`, `make.defaults`, `services`, and `etc/`), shared defaults (`hosts/common/`), and the zero-dependency Python 3 CLI (`bin/locezos` + `src/locezos/`). Personal host definitions live in a separate garden repository (e.g. [`locez/locezos-blooms`](https://github.com/locez/locezos-blooms), bound via `~/.config/locezos/garden`, `LOCEZOS_GARDEN`, or `--garden <path>`), while single-repo mode (`locezos init` directly inside `locezos`) remains supported out of the box.

## Public Repository Privacy Rule
- **NEVER** commit secrets, credentials, private keys, tokens, LAN IPs, MAC addresses, or disk UUIDs.
- Only commit public-safe configs under `hosts/{common,<host>}/etc/`.

## Where Things Belong
- **`src/locezos/`**: Zero-dependency Python 3 package (`config`, `context`, `layers`, `portage`, `mixins`, `mix`, `init_host`, `deploy`, `plugins`, `completions`, `cli`) with external `templates/` (for `seed`/`init`/`mix` scaffolds) and standalone POSIX `scripts/*.sh` (for SSH `deploy`).
- **`profiles/mixins/<domain>/` & `profiles/mixins.toml`**: First-class feature modules (`core` & `desktop` tiers are pure `::gentoo`; `extra` tier explicitly declares required overlays in `profiles/mixins.toml`).
  - Mixins may ship `etc/` files and `services` / `user-services` alongside Portage files; `locezos bloom` merges `/etc` across `framework common -> active mixins -> garden common -> host` and excludes non-Portage files when syncing `/var/db/repos/`.
  - Keep `packages` alphabetically sorted, avoid global `USE` flags in core mixins (maximize `binpkg` hits), and document every `package.accept_keywords` entry with a `#` comment.
  - Every upstream mixin directory must be registered in `profiles/mixins.toml` (`tier`, `arches`, `overlays`, `binpkg_friendly`, `services`, `summary`).
- **`profiles/hosts/<host>/` & `hosts/<host>/`** (in your garden repository, e.g. `~/locezos-blooms`, or locally in single-repo mode):
  - Host profile entrypoints (`parent` composes Gentoo base profile + `locezos:mixins/<domain>` cross-repo, or `../../mixins/<domain>` in single-repo mode; hardware `make.defaults`; host-only `packages` / `package.use` / `package.mask`; exclude inherited packages via `-cat/pkg`).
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
   - Custom garden mixins: place new or overriding mixins in `<garden>/profiles/mixins/<name>/` (optionally with `parent` referencing `locezos:mixins/<upstream>`); `locezos init` discovers and prioritizes them automatically.
   - Local on Gentoo: `locezos init [host] --preset server|desktop|minimal [--binhost official|ustc|tuna] [--no-binpkg]`.
   - Remote over SSH (from Debian/Ubuntu/Gentoo): `locezos deploy root@<host> [--preset server] [--reinstall] [--name <alias>]`.
   - Generates `profiles/hosts/<host>/` + `hosts/<host>/` (including `binrepos.conf` for `binpkg`, `sshd`/`nftables`/`fail2ban` for `hardening`, and `locezos bloom` auto-runs `getuto` if `/etc/portage/gnupg` is missing).
1. **Compose mixins, packages, overlays, or USE flags**:
   - Interactive/declarative host composition via `locezos mix`:
     - `locezos mix` (`show`): inspect active mixins, `+added`/`-excluded` host packages, and extra overlays.
     - `locezos mix add <mixin | cat/pkg | cat/pkg::overlay ...>`: add whole mixin(s) (arch-validated), add single package(s), or add overlay package(s) with single-package keyword (`cat/pkg::<overlay> ~<arch>` in `00-overlays`, never `*/*::<overlay>` by default).
     - `locezos mix pick <mixin> <pkg...>`: cherry-pick package(s) (atom or unambiguous short name) plus matching `package.use` / `package.accept_keywords` rules from a mixin chain.
     - `locezos mix overlay add <name> [git-uri] [--all-keywords]` / `rm <name>`: declare or remove custom overlays in `hosts/<host>/repos.conf/` (auto-resolves Gentoo's `repositories.xml` when URI is omitted).
   - Or edit shared `profiles/mixins/<domain>/packages` directly for fleet-wide changes.
   - Preview without root changes: `locezos bloom portage --dry-run` and `locezos weave --dry-run`.
   - Apply config & build only new/changed `@profile` packages (fast, avoids full `@world` upgrade): `locezos weave` (Portage `--autounmask-write` + `locezos gather portage` handles any transitive masked dependencies).
2. **Remove a package or mixin**:
   - Run `locezos mix rm <mixin | cat/pkg ...>` (deletes host packages or automatically writes `-cat/pkg` to exclude inherited mixin packages, and cleans single-package `00-overlays` keywords).
   - Run `locezos prune --dry-run`, then `locezos prune` (deselects any redundant `/var/lib/portage/world` overlap and runs interactive `emerge -a --depclean`).
3. **Full system upgrade**:
   - `locezos weave world --sync` (or `locezos weave world`).
4. **Ad-hoc trial packages**:
   - Direct `sudo emerge -av <pkg>` lands in `/var/lib/portage/world` (the temporary sandbox) and shows up in `locezos status`. Either fold it into a mixin + `locezos prune`, or `emerge --deselect <pkg> && locezos prune`.
5. **Config-only changes (`/etc`, systemd units, `eselect`, kernel `.config`)**:
   - Fast (<1s) reconciliation: `locezos bloom` (or scoped: `locezos bloom etc|services|eselect|portage|kernel`).
   - Capture live updates back into the repo: `locezos gather [all|portage|kernel]` (`--running` reads `/proc/config.gz`).
   - `locezos bloom` never overwrites an existing modified `/usr/src/linux/.config` (only auto-seeds when missing); explicit `locezos bloom kernel` deploys it.
6. **Before committing**:
   - If you changed CLI commands/flags in `src/locezos/cli.py`, regenerate completions (`make completions`).
   - Run unit tests (`make test`, includes completion drift check and `sh -n` on all `src/locezos/scripts/*.sh`), strict profile lint (`make lint`), and syntax-check Fish scripts (`fish -n hosts/common/etc/fish/completions/locezos.fish`), check `locezos status`, and review `git diff --stat`.
