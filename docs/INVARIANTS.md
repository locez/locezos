# LocezOS Formal Invariants Specification

This document formally specifies the **43 formal invariants** (16 currently proved, 27 counterexample-bearing covering `CE-01` through `CE-23`) governing `/home/locez/locezos` and its personal garden repositories across all 8 domains: layers, bloom/GC, Draft/TUI, Portage syntax/serialization, templates, security boundaries, hardware/init/doctor, and CLI/AST architecture.

Every invariant is paired 1-to-1 with an executable test method in [tests/test_invariants_formal.py](../tests/test_invariants_formal.py) (`TestProvedInvariants` and `TestCounterexampleInvariants`).

- **Baseline snapshot (pre-Wave 2 HEAD):** **16 PROVED** / **27 COUNTEREXAMPLE** (`CE-01`–`CE-23`).
- **Target post-Wave 2B:** **43 / 43 PROVED** (`PYTHONPATH=src python3 -m unittest tests/test_invariants_formal.py` 100% green).

---

## Summary Table

| ID | Domain | Formal Statement (Domain / Pre → Post) | HEAD Status | Counterexample(s) |
|---|---|---|---|---|
| **INV-L1** | Layers | `resolve_mixin_chain(ctx, prof_dir)` terminates in $O(V + E)$ on arbitrary cyclic `parent` graphs. | **PROVED** | — |
| **INV-L2a** | Layers | Cross-layer `/etc` merge obeys strict precedence: `fw-common < active-mixins (DFS) < garden-common < host`. | **PROVED** | — |
| **INV-L2b** | Layers | Within a single `etc/` directory, static `foo` overrides template `foo.tmpl`. | **COUNTEREXAMPLE** | `CE-13` |
| **INV-L3** | Layers | `repos_conf_dirs` priority matches `rsync -rpci --delete *srcs dst/` (first source wins) for regular files. | **PROVED** | — |
| **INV-L4** | Layers | `resolve_mixin_chain` honors Portage `parent` algebra (`../<sibling>`, `<garden>:mixins/<m>`, diamond `[B, A]` with `B -> A` last-wins). | **COUNTEREXAMPLE** | `CE-09` |
| **INV-L5** | Layers | `HostDraft` matches `system.build_etc_template_vars` and `mix_ops.inherited_mixin_packages` on transitive mixin parents and cross-mixin `-cat/pkg`. | **COUNTEREXAMPLE** | `CE-08` |
| **INV-L6** | Layers | Service merging normalizes bare units (`sshd` ≡ `sshd.service`), resolves `-unit` across chains, and rejects option-like unit names (`-foo`). | **COUNTEREXAMPLE** | `CE-21` |
| **INV-L7** | Layers | `resolve_garden_root` obeys strict precedence: `--garden` > `$LOCEZOS_GARDEN` > enclosing cwd garden (≠ `fw`) > `~/.config/locezos/garden` > `/etc/locezos/garden` > `fw`. | **PROVED** | — |
| **INV-B1** | Bloom/GC | `plan_etc` never modifies/prunes unmanaged `/etc` files or hand-edited orphans, and never escapes `etc_root` via manifest paths. | **COUNTEREXAMPLE** | `CE-14b` |
| **INV-B2** | Bloom/GC | `install -D` on `UPDATE` unlinks a destination symlink without writing through to its target file. | **PROVED** | — |
| **INV-B3** | Bloom/GC | `desired_mode(src)` preserves restricted modes (`0440` `sudoers.d`, `0600` configs, `0700` scripts) independent of caller UID. | **COUNTEREXAMPLE** | `CE-14a` |
| **INV-B4** | Bloom/GC | `plan_etc` / `EtcLayer.reconcile` never emit `NEW`/`UPDATE` onto an existing directory target (preventing non-idempotent temp-file drops). | **COUNTEREXAMPLE** | `CE-14c` |
| **INV-B5** | Bloom/GC | `bloom portage` is idempotent (`plan_portage == []` immediately after `apply_portage`, including symlinks) and cleans removed host Portage dirs. | **COUNTEREXAMPLE** | `CE-15` |
| **INV-B6** | Bloom/GC | Default `bloom` (`explicit=False`) never overwrites a differing live `/usr/src/linux/.config`. | **PROVED** | — |
| **INV-D1** | Draft/TUI | Discard purity: all `HostDraft` mutators before `commit()` perform zero repository writes. | **PROVED** | — |
| **INV-D2a** | Draft/TUI | Round-trip faithfulness: activating a mixin while dropping a redundant host package does NOT exclude (`-cat/pkg`) the package. | **COUNTEREXAMPLE** | `CE-01` |
| **INV-D2b** | Draft/TUI | Round-trip faithfulness: removing a mixin while clearing its stale exclusion does NOT add `cat/pkg` to host packages. | **COUNTEREXAMPLE** | `CE-02` |
| **INV-D2c** | Draft/TUI | Round-trip faithfulness: `HostDraft.add_host_package("cat/pkg::ov")` preserves `::ov` on excluded atoms and matches `load(commit(d))` on inherited atoms. | **COUNTEREXAMPLE** | `CE-05` |
| **INV-D2d** | Draft/TUI | Round-trip faithfulness: updating an existing overlay URI via `HostDraft.add_overlay` appears in `diff_lines()` and persists on `commit()`. | **COUNTEREXAMPLE** | `CE-06` |
| **INV-D3a** | Draft/TUI | `toggle_mixin` is an involution ($f^2 = \mathrm{id}$ preserving original index order) and `cycle_use_override` is a 3-cycle ($f^3 = \mathrm{id}$). | **PROVED** | — |
| **INV-D3b** | Draft/TUI | `toggle_mixin_package` and `toggle_service` are involutions across all reachable draft states. | **COUNTEREXAMPLE** | `CE-07` |
| **INV-D4** | Draft/TUI | Dirty-flag accuracy: `bool(d.diff_lines())` iff `d.commit()` mutates at least one repository file (zero false positives or false negatives). | **COUNTEREXAMPLE** | `CE-06`, `CE-22` |
| **INV-D5** | Draft/TUI | `HostDraft.commit` and `mix add/rm <mixin> --apply` reconcile all affected layers (portage, `/etc`, and services). | **COUNTEREXAMPLE** | `CE-04` |
| **INV-P1** | Portage | Checked-in upstream repository passes `lint_repo(..., is_upstream=True)` with zero errors and zero warnings. | **PROVED** | — |
| **INV-P2** | Portage | `lint_repo` catches forbidden profile syntax inside `package.use/` dirs, unclosed `make.defaults` quotes, non-`*/*` wildcards (`*/foo`), and wrong-typed manifest fields (`overlays = "str"`). | **COUNTEREXAMPLE** | `CE-16a–c` |
| **INV-P3** | Portage | Profile serialization preserves mid-file `packages` comments, handles duplicate `package.use` atom lines & `package.use/` dirs, and leaves zero orphaned `00-overlays` comments. | **COUNTEREXAMPLE** | `CE-16d–f` |
| **INV-P4** | Portage | `write_host_network_config` round-trips arbitrary non-`[network]` `host.toml` keys/subtables/multiline strings as valid TOML. | **COUNTEREXAMPLE** | `CE-20` |
| **INV-T1** | Templates | `build_etc_template_vars` and `read_etc_content` are pure deterministic functions of repo + `host.toml` + active mixins. | **PROVED** | — |
| **INV-T2** | Templates | Port validation (`validate_port_spec`, `set_ssh_port`) and `.tmpl` rendering are total, reject non-ASCII digits (`²`, `٤٤٣`), block runtime `nftables` injection, and safely handle unescaped `$VAR`. | **COUNTEREXAMPLE** | `CE-12` |
| **INV-T3** | Templates | Explicit `host.toml` `forward_policy = "drop"` overrides `containers` mixin `"accept"` and survives unrelated Mix Studio edits. | **COUNTEREXAMPLE** | `CE-03` |
| **INV-S1** | Security | Public repository contains zero secrets, private keys, API tokens, RFC1918 LAN IPs, MAC addresses, or disk UUIDs. | **PROVED** | — |
| **INV-S2** | Security | `plugins.find_plugin` rejects path traversal (`/`, `..`, `-*`, hidden dotfiles). | **PROVED** | — |
| **INV-S3** | Security | Host, overlay, mixin, repo, and completion names prevent path traversal and trailing-`\n` (`$` vs `\Z`) bypasses. | **COUNTEREXAMPLE** | `CE-10` |
| **INV-S4** | Security | Remote SSH (`fleet.py`, `deploy.py`, `scripts/weave_tmux.sh`) and completion generators (`completions.py`) resist shell command and SSH option (`-oProxyCommand=`) injection. | **COUNTEREXAMPLE** | `CE-11` |
| **INV-H1** | Hardware | `init --portable` is offline-deterministic (zero `/proc` or `/sys` probes; fixed `jobs=2`, `emerge_jobs=2`). | **PROVED** | — |
| **INV-H2** | Hardware | `probe_hardware(arch, proc_root, sys_root)` is total on unreadable sysfs nodes, hermetic to injected roots, and `hardware.toml` lint rejects `nan`/`inf` & string-typed lists. | **COUNTEREXAMPLE** | `CE-23` |
| **INV-H3** | Hardware | `recommend_portage_jobs(t, r)` satisfies $1 \le \text{emerge\_jobs} \le \text{make\_jobs} \le \max(1, t)$. | **COUNTEREXAMPLE** | `CE-17c` |
| **INV-H4** | Hardware | `cmd_init` maintains exact `profiles.desc` entries (no prefix collision, updates arch on `--force`) and validates `--ssh-port` in `1..65535`. | **COUNTEREXAMPLE** | `CE-17a,b,d` |
| **INV-H5** | Doctor | `doctor --strict` text mode and `--json` mode agree on health verdict and exit code for every check status (including `fix=None`). | **COUNTEREXAMPLE** | `CE-18` |
| **INV-C1** | CLI/Arch | Full intra-package import graph (static + conditional + lazy handler dispatch + `TYPE_CHECKING`) is strictly acyclic. | **PROVED** | — |
| **INV-C2** | CLI/Arch | Zero cross-module `_private` attribute calls, zero `from .mod import _private`, and zero function-local relative imports across `src/locezos/`. | **PROVED** | — |
| **INV-C3** | CLI/Arch | Every CLI subcommand resolves to a callable handler and checked-in `hosts/common/etc/fish/completions/locezos.fish` matches `render_completions("fish", "locezos")`. | **PROVED** | — |
| **INV-C4** | CLI/Arch | `parse_cli_args`, `complete_engine`, and plugin dispatch agree on `mix use` flags, negated USE completions, mixin `parent` inheritance, and glued short options (`-Hhost`). | **COUNTEREXAMPLE** | `CE-19` |

*(43 discrete formal invariants: 16 PROVED + 27 COUNTEREXAMPLE checks in `tests/test_invariants_formal.py` covering every single `CE-01`..`CE-23`.)*

---

## Part 1: Proof Sketches for Currently Proved Invariants (16)

1. **INV-L1 (Mixin Chain Cycle Termination)** — `src/locezos/system.py:91-116`:
   `_walk` maintains `visited: set[Path]` over resolved directory paths. Before recursing into `target`, it checks `if not target.is_dir() or target in visited: continue` and immediately inserts `visited.add(target)`. Since the filesystem contains finitely many directories $V$, each node is entered at most once and each `parent` edge $e \in E$ is traversed at most once, guaranteeing $O(V + E)$ termination on self-loops and multi-node cycles.

2. **INV-L2a (4-Tier Cross-Layer `/etc` Precedence)** — `src/locezos/system.py:147-166`:
   `collect_etc_map` builds `bases` strictly in order: `common_dirs[0]/etc` (framework) → `active_mixins[0..k-1]/etc` → `common_dirs[1:]/etc` (garden) → `host_dir/etc`. Iterating `bases` in order and assigning `result[etc_rel_path(base, src)] = src` ensures every higher layer deterministically overwrites any lower layer mapping to the same relative `/etc` path (including static host files overriding mixin `.tmpl` files).

3. **INV-L3 (`repos.conf` Precedence Equivalence)** — `src/locezos/portage.py:71, 106-118, 191-193`:
   `repos_conf_dirs` orders sources highest-to-lowest: `[host, garden_common, reversed(active_mixins), fw_common]`. `_plan_dir_sync` records `wanted.setdefault(rel, f)` (first source wins). Empirically and by rsync's multi-source duplicate-file rule, `rsync -rpci --delete s1/ s2/ dst/` also retains the first source's regular file when both define the same relative path.

4. **INV-L7 (Garden Root Resolution Precedence)** — `src/locezos/config.py:127-151`:
   `resolve_garden_root` executes a strict linear cascade of early returns: explicit `--garden` → non-empty `$LOCEZOS_GARDEN` → nearest enclosing `cwd` ancestor satisfying `cand != fw and is_garden_dir(cand)` → first non-comment directory line in `GARDEN_CONFIG_PATHS` (`~/.config/locezos/garden`, `/etc/locezos/garden`) → `fw`.

5. **INV-B2 (`install -D` Symlink Non-Clobber)** — `src/locezos/layers.py:495-505`:
   GNU `install -D -m <mode> src dst` unlinks an existing non-directory `dst` (including a symlink) before creating the regular target file, leaving the symlink's original referent file untouched.

6. **INV-B6 (Non-Destructive Default Kernel Bloom)** — `src/locezos/layers.py:591-614`:
   When `inspect_kernel` returns `ks.state == "DIFF"` and `explicit=False`, `KernelLayer.reconcile` prints a warning and returns `False` without writing `/usr/src/linux/.config`. Overwriting requires explicit `locezos bloom kernel` (`explicit=True`).

7. **INV-D1 (`HostDraft` Discard Purity)** — `src/locezos/draft.py:143-453`:
   All non-`commit()` methods on `HostDraft` operate exclusively on in-memory dataclass fields (`list`, `set`, `dict`, `int`, `str`) with zero filesystem write calls and zero subprocess invocations.

8. **INV-D3a (`toggle_mixin` Involution & `cycle_use_override` 3-Cycle)** — `src/locezos/draft.py:194-203`, `src/locezos/mix_tui_modals.py:217-220`:
   - `toggle_mixin`: removing an active `name` deletes it; re-adding an `orig_mixins` member inserts it at `sum(1 for m in orig_mixins[:idx] if m in mixins)`, restoring exact original order; toggling a non-original member appends and then removes it. Thus `toggle_mixin(toggle_mixin(s, m), m) == s`.
   - `cycle_use_override`: for `default_on=True`, cycles `None → False → True → None`; for `default_on=False`, cycles `None → True → False → None`. Both are exact 3-cycles.

9. **INV-P1 (Checked-In Upstream Hygiene)** — `src/locezos/mixins.py:391-455`:
   `mixins.lint_repo(Context(REPO_ROOT, REPO_ROOT), REPO_ROOT, is_upstream=True)` returns `[]` (all upstream mixins registered in `profiles/mixins.toml`, sorted unique `packages`, valid `make.defaults`, valid `hardware.toml`, valid `package.use` / `package.accept_keywords`).

10. **INV-T1 (Template Rendering Determinism)** — `src/locezos/system.py:171-225`:
    `build_etc_template_vars` and `read_etc_content` depend solely on deterministic TOML/profile reads and `string.Template.substitute`, with zero timestamps, PIDs, randomness, or environment-dependent formatting.

11. **INV-S1 (Public Repository Privacy)** — Repository-wide scan:
    All tracked non-binary files contain zero private keys (`BEGIN .* PRIVATE KEY`), API tokens (`ghp_`, `github_pat_`, `sk-`, `AKIA`), RFC1918 LAN IPs (`10/8`, `172.16/12`, `192.168/16`), MAC addresses, or UUIDs.

12. **INV-S2 (Plugin Path Traversal Safety)** — `src/locezos/plugins.py:22-58`:
    `find_plugin` returns `None` if `not name or "/" in name or name.startswith("-")`. `discover_plugins` only registers direct executable files in `PATH` directories matching `<prog>-<name>`/`locezos-<name>` and direct non-dotfile executables in `<garden>/plugins/`.

13. **INV-H1 (Portable Init Offline Determinism)** — `src/locezos/init_host.py:153-189`:
    When `--portable` is passed, `do_probe = False`, `hw = None`, `hw_tuning` is empty, `jobs = 2`, `emerge_jobs = 2`, and `cpu_flags_line = None` regardless of host CPU/RAM/GPU/sysfs state.

14. **INV-C1 (Strictly Acyclic Full Import DAG)** — `src/locezos/*.py`:
    AST + `cli_parser` lazy-handler graph analysis over all modules (including static imports, module-level conditional imports, `cli.resolve_handler` lazy targets, and `if TYPE_CHECKING:` blocks) yields zero cycles.

15. **INV-C2 (Strict Module Encapsulation)** — `src/locezos/*.py`:
    AST traversal across every module confirms zero cross-module `mod._private` attribute accesses, zero `from .mod import _private` imports, and zero function-local relative imports.

16. **INV-C3 (CLI Handler & Fish Completion Sync)** — `src/locezos/cli_parser.py`, `src/locezos/cli.py`, `src/locezos/completions.py`:
    Every subparser default `handler` resolves via `cli.resolve_handler` to a callable, and checked-in `hosts/common/etc/fish/completions/locezos.fish` equals `completions.render_completions("fish", "locezos")` byte-for-byte.

---

## Part 2: Confirmed Counterexamples (`CE-01` – `CE-23`)

### Critical Severity

- **CE-03 (`INV-T3`) — Silent Firewall Downgrade (`forward_policy = "drop"` → `"accept"`)**:
  - **Root cause:** `draft.py:76, 185` stores only `orig_fwd_policy = str(net.get("forward_policy", "drop"))` without tracking whether `"forward_policy"` was explicitly set in `host.toml`; `mix_ops.py:209` omits `"forward_policy"` whenever `forward_policy == "drop"`.
  - **Trigger:** Host activates `hardening` + `containers` (which sets `forward_policy = "accept"`) and explicitly pins `forward_policy = "drop"` in `host.toml`. Opening Mix Studio reports `"accept"`, and saving an unrelated edit (`ssh_port = 2222`) deletes `forward_policy = "drop"` from `host.toml`, flipping rendered `nftables.conf` from `policy drop;` to `policy accept;`.

- **CE-10 (`INV-S3`) — Path Traversal & Regex `$` Newline Bypasses (6 Vectors)**:
  - **Root causes:**
    1. `system.py:119-137` (`resolve_host`): lacks `HOST_NAME_RE` validation; `resolve_host(ctx, ".")` and `resolve_host(ctx, "..")` succeed on every repo (`hosts/..` and `profiles/hosts/..` both exist as directories).
    2. `mix_ops.py:591-598` (`rm_overlay`): lacks `REPO_NAME_RE` check; `rm_overlay(ctx, spec, "../make")` deletes `hosts/<host>/make.conf` when `hosts/<host>/repos.conf/` exists.
    3. `completions.py:129-136` (`cmd_completions --write`): unvalidated `--name`; `--name ../../pwn` writes arbitrary `.fish` outside repo.
    4. `system.py:98-104` (`resolve_mixin_chain`): no `.resolve().is_relative_to(mixins_root.resolve())` check; `locezos:mixins/../../hosts/common` escapes `profiles/mixins/`.
    5. `context.py:47-57` (`garden_repo_name`/`garden_repo_dst`): unvalidated `profiles/repo_name` (`../../../tmp/evil`) escapes `/var/db/repos/` into `sudo rsync --delete`.
    6. `config.py:42-48`: `HOST_NAME_RE`, `REPO_NAME_RE`, `ATOM_RE` use `$` instead of `\Z`, accepting trailing `\n`; `deploy.py:341` accepts remote `HOSTNAME="common"` and unvalidated IPv6 fallback (`"[2001:db8::1]"`) into `_pull_back_host`.

- **CE-11 (`INV-S4`) — Shell Command & SSH Option Injection**:
  - **Root causes:**
    1. `fleet.py:122, 171`: `f"sh -c {shlex.quote(f'{fh.alias} --host {fh.name} ...')}"` leaves `fh.alias` and `fh.name` unquoted inside the remote `sh -c` command string (`alias = "true; touch /tmp/pwn; #"` achieves RCE).
    2. `src/locezos/scripts/weave_tmux.sh:29-35`: unquoted heredoc `cat > "$RUNNER" <<EOF` double-expands `$ALIAS` and `$HOST_NAME` into predictable `/tmp/locezos-weave-runner.sh` (`ALIAS='echo"; touch /tmp/pwn; #'` achieves RCE).
    3. `completions.py:18, 38, 69, 108`: raw `cmd_name` interpolated into `complete -c {cmd_name}`, `compdef {fn} {cmd_name}`, `complete -F {fn} {cmd_name}`.
    4. `deploy.py:92, 108, 224, 314` & `fleet.py:125, 174`: missing `--` separator before SSH destination (`-oProxyCommand=...`) and unquoted `remote_garden_dir` in `rsync`.

- **CE-14 (`INV-B1`, `INV-B3`, `INV-B4`) — `/etc` Mode Widening, Manifest Traversal & Dir Target Non-Idempotence**:
  - **14a (`system.py:242`, HIGH):** `desired_mode(src)` collapses all modes to `{0644, 0755}` via UID-dependent `os.access(src, os.X_OK)`, widening `0440` (`sudoers.d`) and `0600` configs to world-readable `0644`.
  - **14b (`layers.py:198-200`, CRITICAL):** `etc_root / rel_str` does not enforce containment within `etc_root`; manifest entry `"../outside_victim.txt"` emits `PRUNE` outside `/etc`.
  - **14c (`layers.py:186, 461, 495-512`, MEDIUM):** `if not dst.is_file():` emits `NEW` when `dst` is an existing directory, and GNU `install -D tmp dst` returns `rc=0` creating random files inside `dst/` on every bloom; `KEEP_MODIFIED`-only diffs return `False` while mutating `managed-etc.json`.

### High Severity

- **CE-01 (`INV-D2a`)** — `draft.py:466-498`: `commit()` runs `add_mixin` before `orig_added - added` calls `mix_ops.rm_package`; activating `tools` while removing redundant host pkg `app-misc/mc` causes `rm_package` to write `-app-misc/mc`.
- **CE-02 (`INV-D2b`)** — `draft.py:472-504`: `commit()` runs `rm_mixin` before `orig_excluded - excluded` calls `mix_ops.add_package`; removing `tools` while clearing stale `-app-misc/mc` causes `add_package` to add `app-misc/mc` to host `packages`.
- **CE-12 (`INV-T2`)** — `config.py:56, 60`, `draft.py:310`, `mix_ops.py:206-208`, `system.py:171-225`: `.isdigit()` crashes on `'²'` (`ValueError`) and accepts `'٤٤٣'` (breaks `nft -c -f`); `build_etc_template_vars` does zero runtime validation (`forward_policy = "accept; } #"` injects `nftables.conf`); unescaped `$PATH` in custom `.tmpl` crashes `read_etc_content` with `KeyError`.
- **CE-16 (`INV-P2`, `INV-P3`)** — `mixins.py:222-241, 273, 283, 394-439`, `mix_ops.py:72-92, 409-419, 534-540, 679-684`, `draft.py:55-63`: lint skips `package.use/` dirs, unclosed `make.defaults` quotes, `*/foo` wildcards, and string-typed `overlays`/`services`/`mixins`; `write_packages_file` deletes mid-file comments; duplicate `package.use` atom lines drop/duplicate rules; `rm_package` leaves orphaned `# Single-package keyword` headers in `00-overlays`.
- **CE-17 (`INV-H3`, `INV-H4`)** — `init_host.py:215, 299`, `hardware.py:116`: substring check `f"hosts/{name}" not in desc_text` omits `hosts/web` when `hosts/web-01` exists and leaves stale arch on `--force`; `--ssh-port 99999` writes lint-failing `host.toml`; `recommend_portage_jobs(1, 4.0)` returns `(1, 2)` (`emerge_jobs > cpu_threads`).
- **CE-20 (`INV-P4`)** — `mix_ops.py:181-229`: `write_host_network_config` drops top-level scalar keys, stringifies nested subtables (`"{'x': 1}"`), and emits literal `\n` inside quoted strings producing invalid TOML.

### Medium / Low Severity

- **CE-04 (`INV-D5`)** — `draft.py:466-477` never sets `changed_services=True` on mixin toggles; `mix.py:216-226` never reconciles `EtcLayer`/`ServicesLayer` on `mix add/rm <mixin> --apply`.
- **CE-05 (`INV-D2c`)** — `draft.py:231-237`: `add_host_package("cat/pkg::ov")` drops `::ov` on excluded atoms and adds inherited `cat/pkg::ov` to `draft.added` (diverging from `load(commit(d))`).
- **CE-06 (`INV-D2d`, `INV-D4`)** — `draft.py:424-427, 482-486`: overlay URI edits are invisible to `diff_lines()` and no-ops in `commit()`.
- **CE-07 (`INV-D3b`)** — `draft.py:205-220, 276-297`: `toggle_mixin_package` drops `excluded` and fails to restore on second toggle; `toggle_service` after `disable_service` on a non-mixin/non-orig unit cannot return to disabled.
- **CE-08 (`INV-L5`)** — `draft.py:52, 93, 144-149, 179-187`: `HostDraft` ignores transitive mixin parent network metadata and cross-mixin `-cat/pkg` exclusions.
- **CE-09 (`INV-L4`)** — `system.py:97-113`: `resolve_mixin_chain` ignores `../<sibling>` and `<garden>:mixins/<m>` parents and reverses Portage precedence on `[B, A]` when `B -> A`.
- **CE-13 (`INV-L2b`)** — `system.py:162-165`: within one `etc/` dir, `foo.conf.tmpl` sorts after `foo.conf` and overwrites it.
- **CE-15 (`INV-B5`)** — `portage.py:64, 181-212`: symlinks in managed dirs are counted by `_plan_dir_sync` yet skipped by `rsync -rpci`, causing infinite `[NEW]` drift; deleted `PORTAGE_DIRS` are never pruned from `/etc/portage/`.
- **CE-18 (`INV-H5`)** — `doctor.py:49, 173-186`: `check_git_repo` emits `status="warn", fix=None` on `git status` failure; text `--strict` prints `"sparkling healthy"` and exits `0` while `--json --strict` exits `1`.
- **CE-19 (`INV-C4`)** — `cli_parser.py:263`, `complete_engine.py:72, 224`, `cli.py:258`: `parse_cli_args` misfires on adjacent `mix use` in other commands (`mix add mix use --with-overlays`) and misparses `-ay` as USE flag; `complete_engine` re-suggests `-dvd` and miscomputes standalone garden mixin packages; `_try_dispatch_plugin` misses glued `-Hbox`.
- **CE-21 (`INV-L6`)** — `system.py:228-239`, `layers.py:254, 557-563`, `mix_ops.py:139-141`: service merge fails to normalize `sshd` vs `sshd.service`, allows `--foo` → `-foo` option injection to `systemctl`, and `collect_mixin_details` retains both `unit` and `-unit`.
- **CE-22 (`INV-D4`)** — `draft.py:394-404, 495-505`: toggling `tools` on → excluding `app-misc/mc` → toggling `tools` off yields non-empty `diff_lines()` and `commit()["did_remove"] == True` while mutating 0 files; unsorted `package.use` + idempotent `set_use_flags` falsely marks draft dirty.
- **CE-23 (`INV-H2`)** — `hardware.py:143, 147, 165, 173, 211`, `mixins.py:324`: `probe_hardware` crashes with `PermissionError` on unreadable sysfs nodes and ignores `proc_root` for `cpu_threads`; `hardware.toml` lint accepts `ram_le:nan`/`ram_ge:inf` and string-typed `mixins`.
