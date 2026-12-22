# LocezOS Formal Invariants Specification

This document formally specifies the **49 architectural, algebraic, state-machine, syntax, template, security, hardware, and CLI invariants** governing `/home/locez/locezos` and its personal garden repositories across all 23 modules in `src/locezos/`.

Every invariant is paired 1-to-1 with an executable test method in [tests/test_invariants_formal.py](../tests/test_invariants_formal.py) (`TestProvedInvariants` and `TestCounterexampleInvariants`, executed by `make test`).

- **Current Status:** **49 / 49 PROVED & VERIFIED** (`0` open counterexamples; all 23 baseline counterexamples `CE-01`–`CE-23` and all 6 Wave-2 regressions `NEW-CE-01`–`NEW-CE-06` resolved and regression-locked).

---

## Summary Table (49 / 49 PROVED & VERIFIED)

| ID | Domain | Formal Statement (Domain / Pre → Post) | Status | Verification / Citation |
|---|---|---|---|---|
| **INV-L1** | Layers | `walk_profile_dag` / `resolve_mixin_chain` terminates in $O(V + E)$ on arbitrary cyclic `parent` graphs. | **PROVED** | `system.py:90-131` |
| **INV-L2a** | Layers | Cross-layer `/etc` merge obeys strict precedence: `fw-common < active-mixins (DAG) < garden-common < host`. | **PROVED** | `system.py:144-150` |
| **INV-L2b** | Layers | Within a single `etc/` directory, static `foo` overrides template `foo.tmpl` (`CE-13` fixed). | **PROVED** | `system.py:147` |
| **INV-L3** | Layers | `repos_conf_dirs` priority matches `rsync -rlpci --delete *srcs dst/` (first source wins) for regular files. | **PROVED** | `portage.py:59-84, 114-118` |
| **INV-L4** | Layers | `resolve_mixin_chain` honors Portage `parent` algebra (`../<sibling>`, `<garden>:mixins/<m>`, direct re-list `[B, A]` with `B -> A` last-wins; `CE-09` fixed). | **PROVED** | `system.py:90-131` |
| **INV-L4b** | Layers | Diamond inheritance `[A, B]` (`A -> C`, `B -> C`) orders parent `C` strictly before child `A` across `resolve_mixin_chain`, `_fast_load_profile`, `completions._mixin_pkgs`, and `HostDraft._active_chain` (`NEW-CE-01` fixed). | **PROVED** | `system.py:90-106`, `portage.py:186-226`, `completions.py:114-147`, `draft.py:48-60` |
| **INV-L5** | Layers | `HostDraft` matches `system.build_etc_template_vars` and `mix_ops.inherited_mixin_packages` on transitive mixin parents and cross-mixin `-cat/pkg` (`CE-08` fixed). | **PROVED** | `draft.py:48-72`, `system.py:152-189` |
| **INV-L6** | Layers | Service merging normalizes bare units (`sshd` ≡ `sshd.service`), resolves `-unit` across chains, and rejects option-like unit names (`-foo`; `CE-21` fixed). | **PROVED** | `system.py:198-211`, `layers.py:89-95, 233-254`, `mix_ops.py:86-96, 314-323` |
| **INV-L7** | Layers | `resolve_garden_root` obeys strict precedence: `--garden` > `$LOCEZOS_GARDEN` > enclosing cwd garden (≠ `fw`) > `~/.config/locezos/garden` > `/etc/locezos/garden` > `fw`. | **PROVED** | `config.py:100-112` |
| **INV-B1** | Bloom/GC | `plan_etc` never modifies/prunes unmanaged `/etc` files or hand-edited orphans, and never escapes `etc_root` via manifest paths (`CE-14b` fixed). | **PROVED** | `layers.py:62-81` |
| **INV-B2** | Bloom/GC | `install -D` on `UPDATE` unlinks a destination symlink without writing through to its target file. | **PROVED** | `layers.py:42-55, 222` |
| **INV-B3** | Bloom/GC | `desired_mode(src)` preserves restricted modes (`0440` `sudoers.d`, `0600` configs, `0700` scripts) independent of caller UID (`CE-14a` fixed). | **PROVED** | `system.py:28-29` |
| **INV-B4** | Bloom/GC | `plan_etc` / `_reconcile_etc` emit `CONFLICT_DIR` (never `NEW`/`UPDATE`) onto an existing directory target and never mutate manifest on zero-change runs (`CE-14c` fixed). | **PROVED** | `layers.py:68-71, 199-232` |
| **INV-B5** | Bloom/GC | `bloom portage` is idempotent (`plan_portage == []` immediately after `apply_portage`, including symlinks via `rsync -rlpci`) and cleans removed host Portage dirs (`CE-15` fixed). | **PROVED** | `portage.py:59-80, 86-148` |
| **INV-B6** | Bloom/GC | Default `bloom` (`explicit=False`) never overwrites a differing live `/usr/src/linux/.config`. | **PROVED** | `layers.py:263-278` |
| **INV-B7** | Bloom/GC | `_reconcile_etc` manifest bootstrap records unchanged declared files alongside newly installed files (excluding `CONFLICT_DIR`; `NEW-CE-05` fixed). | **PROVED** | `layers.py:194-232` |
| **INV-D1** | Draft/TUI | Discard purity: all `HostDraft` mutators before `commit()` perform zero repository writes. | **PROVED** | `draft.py:48-235` |
| **INV-D2a** | Draft/TUI | Round-trip faithfulness: activating a mixin while dropping a redundant host package does NOT exclude (`-cat/pkg`) the package (`CE-01` fixed). | **PROVED** | `draft.py:213-262` |
| **INV-D2b** | Draft/TUI | Round-trip faithfulness: removing a mixin while clearing its stale exclusion does NOT add `cat/pkg` to host packages (`CE-02` fixed). | **PROVED** | `draft.py:213-262` |
| **INV-D2c** | Draft/TUI | Round-trip faithfulness: `HostDraft.add_host_package("cat/pkg::ov")` preserves `::ov` on excluded atoms and matches `load(commit(d))` on inherited atoms (`CE-05` fixed). | **PROVED** | `draft.py:103-117, 213-262` |
| **INV-D2d** | Draft/TUI | Round-trip faithfulness: updating an existing overlay URI via `HostDraft.add_overlay` appears in `diff_lines()` and persists on `commit()` (`CE-06` fixed). | **PROVED** | `draft.py:217, 244-246` |
| **INV-D3a** | Draft/TUI | `toggle_mixin` is an involution ($f^2 = \mathrm{id}$ preserving original index order) and `cycle_use_override` is a 3-cycle ($f^3 = \mathrm{id}$). | **PROVED** | `draft.py:73-82`, `mix_tui.py:58-59` |
| **INV-D3b** | Draft/TUI | `toggle_mixin_package` and `toggle_service` are involutions across all reachable draft states (`CE-07` fixed). | **PROVED** | `draft.py:83-102, 141-163` |
| **INV-D4** | Draft/TUI | Dirty-flag accuracy: `bool(d.diff_lines())` iff `d.commit()` mutates at least one repository file (zero false positives or false negatives; `CE-06`, `CE-22` fixed). | **PROVED** | `draft.py:213-262` |
| **INV-D5** | Draft/TUI | `HostDraft.commit` and `mix add/rm <mixin> --apply` reconcile all affected layers (portage, `/etc`, and services; `CE-04` fixed). | **PROVED** | `draft.py:261`, `mix.py:88-103` |
| **INV-P1** | Portage | Checked-in upstream repository passes `lint_repo(..., is_upstream=True)` with zero errors and zero warnings. | **PROVED** | `mixins.py:154-202` |
| **INV-P2** | Portage | `lint_repo` catches forbidden profile syntax inside `package.use/` dirs, unclosed `make.defaults` quotes, non-`*/*` wildcards (`*/foo`), wrong-typed manifest fields, and invalid `presets.toml` (`CE-16a–c` fixed). | **PROVED** | `mixins.py:113-202` |
| **INV-P3** | Portage | Profile serialization preserves `packages` comments, merges duplicate `package.use` atom lines & `package.use/` dirs, and prunes orphaned `00-overlays` comment headers (`CE-16d–f` fixed). | **PROVED** | `mix_ops.py:69-74, 210-216, 293-313`, `system.py:212-219` |
| **INV-P4** | Portage | `write_host_network_config` round-trips arbitrary non-`[network]` `host.toml` keys, subtables, and multiline strings as valid TOML (`CE-20` fixed). | **PROVED** | `mix_ops.py:102-135` |
| **INV-P5** | Portage | PMS pre-release version comparison orders `_alpha < _beta < _pre < _rc < release < _p < -rN` identically in `portage._ver_key` and `completions._use_flags` (`NEW-CE-03` fixed). | **PROVED** | `portage.py:237-244, 264-296`, `completions.py:198-235` |
| **INV-T1** | Templates | `build_etc_template_vars` and `read_etc_content` are pure deterministic functions of repo + `host.toml` + active mixins. | **PROVED** | `system.py:152-197` |
| **INV-T2** | Templates | Port validation (`validate_port_spec`, `parse_port`, `set_ssh_port`) and `.tmpl` rendering are total, reject non-ASCII digits (`²`, `٤٤٣`), block runtime `nftables` injection, and safely preserve unescaped `$VAR` via `safe_substitute` (`CE-12` fixed). | **PROVED** | `config.py:43-47`, `system.py:84-88, 152-197` |
| **INV-T3** | Templates | Explicit `host.toml` `forward_policy = "drop"` overrides `containers` mixin `"accept"` and survives unrelated Mix Studio edits (`CE-03` fixed). | **PROVED** | `system.py:152-182`, `draft.py:45, 70-72, 182-185, 259-260`, `mix_ops.py:123-135` |
| **INV-T4** | Templates | `init --from <host> --ssh-port <p>` preserves explicit `forward_policy = "drop"` and `init --host X --from X --force` avoids `SameFileError` (`NEW-CE-04` fixed). | **PROVED** | `init_host.py:152-160` |
| **INV-S1** | Security | Public repository contains zero secrets, private keys, API tokens, RFC1918 LAN IPs, MAC addresses, or disk UUIDs (also enforced by `lint_repo` privacy guard). | **PROVED** | `mixins.py:20-25, 196-198` |
| **INV-S2** | Security | `plugins.find_plugin` rejects path traversal (`/`, `.`, `..`, `-*`, hidden dotfiles). | **PROVED** | `plugins.py:16-25` |
| **INV-S3** | Security | Host, overlay, mixin, repo, and completion names prevent path traversal and trailing-`\n` (`\Z` anchor) bypasses (`CE-10` fixed). | **PROVED** | `config.py:22-25`, `context.py:33-50`, `system.py:108-142`, `mix_ops.py:286-291`, `completions.py:341-360`, `deploy.py:113-145` |
| **INV-S4** | Security | Remote SSH (`fleet.py`, `deploy.py`, `scripts/weave_tmux.sh`) and completion generators (`completions.py`) resist shell command and SSH option (`-oProxyCommand=`) injection (`CE-11` fixed). | **PROVED** | `fleet.py:68-73`, `deploy.py:36-60, 113-145`, `scripts/weave_tmux.sh:10-54`, `completions.py:341-346` |
| **INV-H1** | Hardware | `init --portable` is offline-deterministic (zero `/proc` or `/sys` probes; fixed `jobs=2`, `emerge_jobs=2`). | **PROVED** | `init_host.py:102-117` |
| **INV-H2** | Hardware | `probe_hardware(arch, proc_root, sys_root)` is total on unreadable sysfs nodes, hermetic to injected roots, and `hardware.toml` lint rejects `nan`/`inf` & string-typed lists (`CE-23` fixed). | **PROVED** | `hardware.py:71-109, 113-130`, `mixins.py:102-111, 173-179` |
| **INV-H3** | Hardware | `recommend_portage_jobs(t, r)` satisfies $1 \le \text{emerge\_jobs} \le \text{make\_jobs} \le \max(1, t)$ (`CE-17c` fixed). | **PROVED** | `hardware.py:61-67` |
| **INV-H4** | Hardware | `cmd_init` maintains exact `profiles.desc` entries (no prefix collision, updates arch on `--force`) and validates `--ssh-port` in `1..65535` (`CE-17a,b,d` fixed). | **PROVED** | `init_host.py:28-32, 70-82` |
| **INV-H5** | Doctor | `doctor --strict` text mode and `--json` mode agree on health verdict and exit code for every check status including `fix=None` (`CE-18` fixed). | **PROVED** | `doctor.py:87-107` |
| **INV-H6** | Doctor | `doctor._unread_news_count` handles unreadable `/var/lib/gentoo/news/news-*.unread` (`PermissionError`/`OSError`) by returning `None` for clean `eselect` fallback (`NEW-CE-06` fixed). | **PROVED** | `doctor.py:42-60` |
| **INV-C1** | CLI/Arch | Full 23-module intra-package import graph (static + conditional + `importlib.import_module` + `CLI_SCHEMA` lazy handlers + `TYPE_CHECKING`) is strictly acyclic. | **PROVED** | `src/locezos/*.py` (AST verified) |
| **INV-C2** | CLI/Arch | Zero cross-module `_private` attribute calls, zero `from .mod import _private`, and zero function-local relative imports across `src/locezos/`. | **PROVED** | `src/locezos/*.py` (AST verified) |
| **INV-C3** | CLI/Arch | Every CLI subcommand resolves to a callable handler and checked-in `hosts/common/etc/fish/completions/locezos.fish` matches `render_completions("fish", "locezos")`. | **PROVED** | `cli.py:37-52, 83-85`, `completions.py:341-346` |
| **INV-C4** | CLI/Arch | `parse_cli_args`, `completions.compute_completions`, and plugin dispatch agree on `mix use` flags (`-ay`, non-misfire on other subcmds), negated USE completions, mixin `parent` inheritance, and glued short options (`-Hhost`; `CE-19` fixed). | **PROVED** | `cli.py:54-81, 91-99`, `completions.py:114-147, 237-253` |
| **INV-C5** | CLI/Arch | `locezos __complete` handles `mix use cat/pkg<TAB>` via keyword `cat=` and direct `mmap`+`bisect` TSV lookup without `TypeError` (`NEW-CE-02` fixed). | **PROVED** | `completions.py:168-196, 315` |

---

## Proof Arguments & Fix Summaries by Domain

### 1. Layer & Mixin Composition Algebra (`INV-L1` – `INV-L7`)
- **`INV-L1`, `INV-L4`, `INV-L4b`** (`src/locezos/system.py:90-131`, `src/locezos/portage.py:186-226`, `src/locezos/completions.py:114-147`, `src/locezos/draft.py:48-60`):
  `walk_profile_dag(root, get_parents)` initializes `visited = {root}` and runs forward post-order DFS for transitive ancestors (`for p in get_parents(cur): _walk(p); order.append(cur)`), guaranteeing $O(V + E)$ termination on arbitrary cycles and topological order `[C, A, B]` on every diamond `host -> [A, B]` (`A -> C`, `B -> C`). For direct children of `root`, if a later direct parent `p` was already visited transitively via an earlier sibling (`host -> [B, A]` with `B -> A`), `p` is moved to the end (`[B, A]`), honoring Portage last-entry-wins precedence. `resolve_mixin_chain` resolves upstream `<repo>:mixins/`, garden `<garden>:mixins/`, `../../mixins/`, and sibling `../<m>` while verifying `.resolve().is_relative_to(m_root)`.
- **`INV-L2a`, `INV-L2b`** (`src/locezos/system.py:144-150`):
  `collect_etc_map` iterates layers strictly in order `fw-common → active-mixins → garden-common → host` and within each `etc/` sorts files by `(p.suffix != ".tmpl", p)` so static files always overwrite same-layer `.tmpl` files.
- **`INV-L3`** (`src/locezos/portage.py:59-84, 114-118`):
  `repos_conf_dirs` orders `[host, reversed(garden_common), reversed(active_mixins), fw_common]`; `_plan_dir_sync` uses `wanted.setdefault(rel, meta)` (first wins), matching `rsync -rlpci --delete` multi-source precedence.
- **`INV-L5`** (`src/locezos/draft.py:48-72`):
  `HostDraft._active_chain()` expands transitive parent chains identically to `walk_profile_dag`; `active_inherited_pkgs()`, `effective_services()`, and `effective_network_summary()` fold raw mixin packages, services, and `system.resolve_network_policy` over `_active_chain()`.
- **`INV-L6`** (`src/locezos/system.py:198-211`, `src/locezos/layers.py:89-95, 233-254`, `src/locezos/mix_ops.py:86-96, 314-323`):
  `normalize_service_unit` strips leading `-` once, rejects empty, `-`-prefixed, `/`-containing, or whitespace units, and appends `.service` when `.` is absent; `systemctl` invocations pass `--` before unit arguments.
- **`INV-L7`** (`src/locezos/config.py:100-112`):
  `resolve_garden_root` applies an exact linear early-return cascade (`explicit` → `LOCEZOS_GARDEN` → enclosing cwd garden ≠ `fw` → `GARDEN_CONFIG_PATHS` → `fw`).

### 2. `bloom` Idempotence & `/etc` Managed-File GC Safety (`INV-B1` – `INV-B7`)
- **`INV-B1`, `INV-B4`, `INV-B7`** (`src/locezos/layers.py:62-81, 194-232`):
  `_plan_etc_full` rejects absolute paths, `..` components, symlinks, and any resolved target outside `etc_root.resolve()`. Existing non-symlink directory targets emit `CONFLICT_DIR` (never `NEW`/`UPDATE`), preventing `install -D` from dropping files into directories. `_reconcile_etc` mutates `managed-etc.json` only when actual filesystem mutations occur (or on initial clean bootstrap) and merges `_declared_etc_hashes(ctx, spec, skip=conflicts)` into the saved manifest so unchanged declared files are always tracked.
- **`INV-B2`, `INV-B3`** (`src/locezos/layers.py:42-55, 222`, `src/locezos/system.py:28-29`):
  GNU `install -D` unlinks destination symlinks without clobbering their targets; `desired_mode(src)` computes `stat.S_IMODE(src.stat().st_mode) & 0o755` (UID-independent; preserves `0440`, `0600`, `0700`, `0644`, `0755` while normalizing `0664/0666 → 0644` and `0775 → 0755`).
- **`INV-B5`** (`src/locezos/portage.py:59-80, 86-148`):
  `_walk_entries` tracks symlinks via `e.is_symlink()` + `os.readlink`, matching `rsync -rlpci --delete`, and `_plan_portage_ops` emits `prune_dir` when a previously bloomed `PORTAGE_DIRS` directory is removed from the host repo.
- **`INV-B6`** (`src/locezos/layers.py:263-278`):
  `_reconcile_kernel` skips overwriting `ks.state == "DIFF"` unless `explicit=True` (`locezos bloom kernel`).

### 3. Draft / `mix_ops` / `mix_tui` State-Machine Laws (`INV-D1` – `INV-D5`)
- **`INV-D1`** (`src/locezos/draft.py:48-235`): All non-`commit()` methods mutate only in-memory `HostDraft` state.
- **`INV-D2a–d`, `INV-D4`, `INV-D5`** (`src/locezos/draft.py:103-117, 213-262`, `src/locezos/mix.py:88-103`):
  `HostDraft._plan()` is the single source of truth shared by `diff_lines()` and `commit()`. It separates host-only package drops (`pkg_drop`), inherited exclusions (`excl_add`, filtered against `active_inherited_pkgs()`), exclusion removals (`excl_drop`), overlay keyword unlocks (`pkg_ov`), and overlay URI updates (`ov_set`), eliminating order-dependent corruption (`CE-01`/`CE-02`/`CE-05`/`CE-06`/`CE-22`). Both `HostDraft.commit()` (`changed_services` on `mixin_add`/`mixin_rm`) and `mix.apply_after_mix(..., changed_mixins=True)` reconcile `etc` and `services`.
- **`INV-D3a`, `INV-D3b`** (`src/locezos/draft.py:73-102, 141-163`, `src/locezos/mix_tui.py:58-59`):
  `toggle_mixin` preserves exact original relative order; `toggle_mixin_package` records `_unexcl_pick` to restore prior exclusions on unpick; `toggle_service` tracks `_dis_toggle` so force-disabled non-mixin units invert cleanly; `cycle_use_override` forms an exact 3-cycle for both `default_on` values.

### 4. Portage Syntax, Serialization & Version Ordering (`INV-P1` – `INV-P5`)
- **`INV-P1`, `INV-P2`** (`src/locezos/mixins.py:113-202`):
  `lint_repo` validates directory-form `package.use/`/`package.accept_keywords/`/`package.mask/`, rejects any `*` wildcard in profile atoms, checks unclosed quotes in `make.defaults`, type-checks `list[str]` fields in `mixins.toml`/`hardware.toml`, validates `presets.toml` (upstream + garden), and returns `[]` on the upstream repo.
- **`INV-P3`, `INV-P4`** (`src/locezos/mix_ops.py:69-74, 102-135, 210-216, 293-313`, `src/locezos/system.py:212-219`):
  `read_packages_file` preserves all comment lines; `read_use_rules` and `set_use_flags` merge duplicate atom entries across `package.use` files/dirs into one canonical line; `prune_overlay_keywords` cleans orphaned `# Single-package keyword` / `# Allow packages from` headers; `_emit_toml` escapes control chars/newlines and emits valid nested TOML tables and top-level scalars.
- **`INV-P5`** (`src/locezos/portage.py:237-244, 264-296`, `src/locezos/completions.py:198-235`):
  Suffix tuples terminate with sentinel `(0, 0)`, ordering `_alpha (-4) < _beta (-3) < _pre (-2) < _rc (-1) < release (0) < _p (+1)` identically to Portage PMS Section 3.3.

### 5. Template Rendering & Network Policy (`INV-T1` – `INV-T4`)
- **`INV-T1` – `INV-T4`** (`src/locezos/config.py:43-47`, `src/locezos/system.py:84-88, 152-197`, `src/locezos/init_host.py:152-160`):
  `validate_port_spec` enforces ASCII digits (`token.isascii()` and `p.isdigit()`) in `1..65535` with `lo <= hi`. `resolve_network_policy` runtime-validates all ports and `forward_policy in ("drop", "accept")`, tracks `explicit_forward_policy` so explicit `host.toml` `"drop"` overrides `containers` mixin `"accept"` across `bloom`, `HostDraft`, and `init --from`, and `read_etc_content` uses `Template.safe_substitute` so unescaped `$VAR` in custom templates never crashes.

### 6. Security & Boundary Invariants (`INV-S1` – `INV-S4`)
- **`INV-S1`, `INV-S2`** (`src/locezos/mixins.py:20-25, 196-198`, `src/locezos/plugins.py:16-25`):
  Zero sensitive material in tracked repo files (enforced by `PRIVACY_PATTERNS` in `lint_repo`); `plugins.find_plugin` rejects empty, `/`-containing, and `-`/`.`-prefixed names.
- **`INV-S3`** (`src/locezos/config.py:22-25`, `src/locezos/context.py:33-50`, `src/locezos/system.py:108-142`, `src/locezos/mix_ops.py:286-291`, `src/locezos/completions.py:341-360`, `src/locezos/deploy.py:113-145`):
  All identifier regexes anchor with `\Z`; `resolve_host`, `rm_overlay`, `cmd_completions --write`, `resolve_mixin_chain`, `Context.garden_repo_dst`, and `cmd_deploy` enforce both regex validation and `.resolve().is_relative_to(...)` containment.
- **`INV-S4`** (`src/locezos/fleet.py:68-73`, `src/locezos/deploy.py:36-60, 113-145`, `src/locezos/scripts/weave_tmux.sh:10-54`, `src/locezos/completions.py:341-346`):
  `fleet._ssh_cmd` and `deploy` validate alias/host/port/target, pass `--` before SSH targets, and quote all remote arguments with `shlex.quote` (no unquoted inner `sh -c`); `weave_tmux.sh` uses a `0700` per-UID state dir, `mktemp`, and single-quoted `<<'EOF'` runner; `render_completions` validates `CMD_NAME_RE`.

### 7. Hardware Probe, `init` & `doctor` (`INV-H1` – `INV-H6`)
- **`INV-H1` – `INV-H4`** (`src/locezos/hardware.py:61-130`, `src/locezos/init_host.py:28-32, 70-117`, `src/locezos/mixins.py:102-111`):
  `init --portable` skips all `/proc`/`/sys` probes; `probe_hardware` wraps every sysfs read in `try/except OSError` and derives `cpu_threads`/container markers hermetically when custom roots are injected; `recommend_portage_jobs` enforces $1 \le \text{emerge\_jobs} \le \text{make\_jobs} \le \max(1, t)$; `_update_profiles_desc` matches exact column 2 (`p[1] == f"hosts/{host}"`) and replaces stale arch on `--force`; `cmd_init` validates `--ssh-port` via `system.parse_port`; `_valid_hw_atom` requires `math.isfinite`.
- **`INV-H5`, `INV-H6`** (`src/locezos/doctor.py:42-60, 87-107`):
  `cmd_doctor` computes `ok = (nf == 0 and nw == 0)` once and uses the identical boolean for text output, JSON output, and `--strict` exit code; `_unread_news_count` catches `OSError` and returns `None` for clean `eselect` fallback.

### 8. CLI Parser, Completions & AST Architecture (`INV-C1` – `INV-C5`)
- **`INV-C1` – `INV-C5`** (`src/locezos/cli.py:37-99`, `src/locezos/completions.py:114-147, 168-196, 237-360`):
  Full AST + dynamic `importlib.import_module` + `CLI_SCHEMA` handler audit proves the 23-module graph is strictly acyclic with zero cross-module `_private` accesses and zero function-local relative imports. `_scan_globals` handles glued short options (`-Hbox`, `-Gpath`) for both plugin dispatch and `mix use` rewriting (expanding `-ay` and scoping rewrites strictly to `mix use`); `_walk_state` treats negated USE flags (`-dvd`) as positionals; `_pkg_prefix` performs direct mtime-validated `mmap`+`bisect` lookup with keyword `cat=` (`mix use cat/pkg<TAB>`).
