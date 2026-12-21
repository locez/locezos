# AGENTS.md — LocezOS Declarative Gentoo Playbook

This repository (`locez/locezos`, **public**) declaratively manages multi-host Gentoo systems (`gentoo` x86_64 desktop, `mortis` aarch64 server) using native Portage Profile Mixins and the zero-dependency Python 3 CLI `./locezos`.

## Public Repository Privacy Rule
- **NEVER** commit secrets, credentials, private keys, tokens, LAN IPs, MAC addresses, or disk UUIDs.
- Only commit public-safe configs under `hosts/{common,<host>}/etc/`.

## Where Things Belong
- **`profiles/mixins/<domain>/`**: Reusable cross-architecture feature modules (`binpkg`, `hardening`, `base`, `tools`, `gentoo-dev`, `dev`, `ai`, `containers`, `embedded`, `desktop-plasma`, `input`, `im`, `media`, `streaming`, `gaming`).
  - `packages`: Atoms without `*` populate `@profile` (automatically included in `@world`).
  - `package.use` / `package.accept_keywords` / `make.defaults`: Scoped to that domain.
- **`profiles/hosts/<host>/`**: Host profile entrypoints (`parent` composes Gentoo base profile + mixins; hardware `make.defaults`; host-only `packages` / `package.use` / `package.mask`).
  - Exclude an inherited mixin package on a specific host with `-cat/pkg` in `profiles/hosts/<host>/packages`.
- **`hosts/{common,<host>}/`**:
  - Thin `/etc/portage/` overrides (`make.conf`, `repos.conf/`, optional `binrepos.conf/`, `env/`, `package.env/`, `package.accept_keywords/00-overlays`, `zz-autounmask`).
  - Whitelisted `/etc/` files under `etc/` (preserve `+x` bit for executables like `gnupg/pinentry-auto`).
  - `services` / `user-services` (prefix with `-` to disable conflicting units), `eselect`, `crossdev.targets`, and optional tracked `kernel/config` (`gentoo` only; `mortis` does not use a Gentoo kernel).

## Portage Profile Syntax Constraints (Important)
- Profile `package.use` and `package.accept_keywords` do **NOT** allow `*/*` wildcards or `USE_EXPAND:` colon syntax.
  - Set `USE_EXPAND` (`VIDEO_CARDS`, `CPU_FLAGS_*`, `L10N`, etc.) in `make.defaults` (use `-*` first to reset Gentoo defaults).
  - Keep overlay-wide wildcards (e.g. `*/*::locez ~amd64`) in `hosts/<host>/package.accept_keywords/00-overlays`.
- Profile `packages` must be a single file (not a directory).

## Standard Declarative Workflow
0. **Bootstrap a new machine / VPS**:
   - Local on Gentoo: `locezos init [host] --preset vps|server|desktop|minimal [--binhost official|ustc|tuna] [--no-binpkg]`.
   - Remote over SSH (from Debian/Ubuntu/Gentoo): `locezos deploy root@<host> [--preset vps] [--reinstall] [--name <alias>]`.
   - Generates `profiles/hosts/<host>/` + `hosts/<host>/` (including `binrepos.conf` for `binpkg`, `sshd`/`nftables`/`fail2ban` for `hardening`, and `locezos bloom` auto-runs `getuto` if `/etc/portage/gnupg` is missing).
1. **Add or modify a package / USE flag**:
   - Place shared packages in the matching `profiles/mixins/<domain>/packages` (and USE/keywords alongside it), or host-only packages in `profiles/hosts/<host>/packages`.
   - Preview without root changes: `locezos bloom portage --dry-run` and `locezos weave --dry-run`.
   - Apply config & build only new/changed `@profile` packages (fast, avoids full `@world` upgrade): `locezos weave`.
2. **Remove a package**:
   - Delete it from `profiles/mixins/.../packages` (or exclude with `-cat/pkg` in `profiles/hosts/<host>/packages`).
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
   - Verify syntax (`python3 -c 'import ast, pathlib; ast.parse(pathlib.Path("locezos").read_text())'` and `fish -n hosts/common/etc/fish/completions/locezos.fish`), check `locezos status`, and review `git diff --stat`.
