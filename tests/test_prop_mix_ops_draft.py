"""Property-based & stateful model tests for `mix_ops`, `mix`, and transactional `HostDraft`.

Covers historical bugs: B41, B42, B43, B44, B49, B50, B54, B55, B56, B57, B58, B67, B68, B69,
B77, B82.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from locezos import cli, config, draft as draft_lib, mix, mix_ops, mixins, portage, system
from locezos.context import Context

from helpers import make_host_ctx
from prop_engine import (
    RuleBasedStateMachine,
    booleans,
    invariant,
    just,
    lists,
    one_of,
    property_test,
    rule,
    run_state_machine,
    sampled_from,
    sets,
    tuples,
)
from prop_strategies import (
    st_adversarial_atom,
    st_adversarial_use_flag,
    st_host_network_cfg,
    st_invalid_port_spec,
    st_portage_atom,
    st_repo_name,
    st_sibling_atom_pair,
    st_systemd_unit,
    st_use_flag_list,
    st_valid_port,
    st_valid_port_spec,
)


def _examples(default: int) -> int:
    raw = os.environ.get("LOCEZOS_PROP_EXAMPLES", "").strip()
    return max(1, int(raw)) if raw.isdigit() and int(raw) > 0 else default


def _tree_digest(root: Path) -> dict[str, bytes]:
    snap: dict[str, bytes] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            snap[p.relative_to(root).as_posix()] = p.read_bytes()
    return snap


class TestPropMixOpsAndDraft(unittest.TestCase):
    """P3.1–P3.7: Package lifecycle, pick boundary, overlay cleanup, USE merge, network TOML, adopt & Draft FSM."""

    @property_test(
        examples=_examples(25),
        ops=lists(
            tuples(
                sampled_from(("add", "rm")),
                sampled_from((
                    "app-misc/mc",
                    "net-misc/telnet-bsd",
                    "app-misc/fastfetch",
                    "app-misc/coolpkg::guru",
                    "app-misc/coolpkg",
                    "app-misc/stdpkg::gentoo",
                )),
            ),
            min_size=1,
            max_size=8,
        ),
        has_wildcard=booleans(),
    )
    def test_p3_1_package_add_rm_restore_and_overlay_kw_lifecycle(
        self,
        ops: list[tuple[str, str]],
        has_wildcard: bool,
    ) -> None:
        """Covers B42, B43, B44."""
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "mybox", arch="amd64")
            spec = system.resolve_host(ctx, "mybox")
            ov_kw = spec.host_dir / "package.accept_keywords" / "00-overlays"
            if has_wildcard:
                ov_kw.parent.mkdir(parents=True, exist_ok=True)
                ov_kw.write_text("# Wildcard\n*/*::guru ~amd64\n", encoding="utf-8")

            with contextlib.redirect_stdout(io.StringIO()):
                for action, target in ops:
                    if action == "add":
                        mix_ops.add_package(ctx, spec, "amd64", target)
                    else:
                        mix_ops.rm_package(ctx, spec, target)

            # Invariant 1: profile packages file is sorted, deduplicated, never holds both a and -a
            _, atoms = mix_ops.read_packages_file(spec.prof_dir / "packages")
            self.assertEqual(atoms, sorted(set(atoms)))
            pos = {a for a in atoms if not a.startswith("-")}
            neg = {a[1:] for a in atoms if a.startswith("-")}
            self.assertEqual(pos & neg, set())

            # Invariant 2: ::gentoo never gets written to 00-overlays; wildcard suppresses single-pkg line;
            # 00-overlays is never left comment-only
            if ov_kw.is_file():
                kw_txt = ov_kw.read_text(encoding="utf-8")
                self.assertNotIn("::gentoo", kw_txt)
                active_lines = [l.strip() for l in kw_txt.splitlines() if l.strip() and not l.strip().startswith("#")]
                self.assertTrue(len(active_lines) > 0, "Empty/comment-only 00-overlays left behind")
                if has_wildcard:
                    self.assertNotIn("app-misc/coolpkg::guru", kw_txt)

            # Invariant 3: always passes strict repo lint
            with mock.patch.object(config, "INIT_PRESETS", {}):
                self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

    @property_test(
        examples=_examples(25),
        pair=st_sibling_atom_pair(),
        use_short=booleans(),
    )
    def test_p3_2_pick_from_mixin_exact_atom_boundary(self, pair: tuple[str, str], use_short: bool) -> None:
        """Covers B41."""
        base_atom, sibling_atom = pair
        short_name = base_atom.split("/", 1)[1]
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "mybox", arch="amd64")
            mpath = ctx.framework_root / "profiles" / "mixins" / "gaming"
            (mpath / "packages").write_text("\n".join(sorted((base_atom, sibling_atom))) + "\n", encoding="utf-8")
            (mpath / "package.use").write_text(
                f"{base_atom} pipewire\n"
                f"{base_atom}:0 vaapi\n"
                f"{sibling_atom} gtk\n",
                encoding="utf-8",
            )
            (mpath / "package.accept_keywords").write_text(
                f"# Test\n"
                f"{base_atom} ~amd64\n"
                f">={base_atom}-2.1 ~amd64\n"
                f"{sibling_atom} ~amd64\n",
                encoding="utf-8",
            )
            spec = system.resolve_host(ctx, "mybox")
            with contextlib.redirect_stdout(io.StringIO()):
                mix_ops.pick_from_mixin(ctx, spec, "gaming", [short_name if use_short else base_atom])

            pkgs = (spec.prof_dir / "packages").read_text(encoding="utf-8")
            puse = (spec.prof_dir / "package.use").read_text(encoding="utf-8")
            pkw = (spec.prof_dir / "package.accept_keywords").read_text(encoding="utf-8")
            self.assertIn(base_atom, pkgs)
            self.assertNotIn(sibling_atom, pkgs)
            self.assertIn(f"{base_atom} pipewire", puse)
            self.assertIn(f"{base_atom}:0 vaapi", puse)
            self.assertNotIn(sibling_atom, puse)
            self.assertIn(f">={base_atom}-2.1 ~amd64", pkw)
            self.assertNotIn(sibling_atom, pkw)

    @property_test(
        examples=_examples(25),
        ov=st_repo_name(valid=True),
        split=booleans(),
    )
    def test_p3_3_overlay_rm_word_boundary_and_reserved_guard(self, ov: str, split: bool) -> None:
        """Covers B42, B68."""
        ov2 = f"{ov}2"
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "mybox", arch="amd64", split=split)
            spec = system.resolve_host(ctx, "mybox")

            # Reserved repos (including split garden_repo_name!) must be rejected
            for reserved in ctx.reserved_repos:
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                    mix_ops.add_overlay(ctx, spec, reserved, uri="https://example.org/x.git")
                self.assertEqual(cm.exception.code, 1)
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm2:
                    mix_ops.rm_overlay(ctx, spec, reserved)
                self.assertEqual(cm2.exception.code, 1)

            with contextlib.redirect_stdout(io.StringIO()):
                mix_ops.add_overlay(ctx, spec, ov, uri=f"https://example.org/{ov}.git", all_keywords=True)
                mix_ops.add_package(ctx, spec, "amd64", f"app-misc/bar::{ov2}")
                mix_ops.rm_overlay(ctx, spec, ov)

            kw_path = spec.host_dir / "package.accept_keywords" / "00-overlays"
            self.assertTrue(kw_path.is_file())
            kw_text = kw_path.read_text(encoding="utf-8")
            self.assertNotIn(f"::{ov} ", kw_text)
            self.assertIn(f"app-misc/bar::{ov2} ~amd64", kw_text)

    @property_test(
        examples=_examples(30),
        atom=st_portage_atom(),
        first_flags=st_use_flag_list(min_size=1, max_size=5, allow_opposing=True),
        second_flags=st_use_flag_list(min_size=1, max_size=5, allow_opposing=True),
        replace=booleans(),
        use_is_dir=booleans(),
        bad_atom=one_of(
            st_adversarial_atom().filter(lambda a: not a.endswith("\n")),
            just("app-misc/foo\nbar"),
        ),
        bad_flag=st_adversarial_use_flag(),
    )
    def test_p3_4_set_use_flags_dedup_replace_and_syntax_guard(
        self,
        atom: str,
        first_flags: list[str],
        second_flags: list[str],
        replace: bool,
        use_is_dir: bool,
        bad_atom: str,
        bad_flag: str,
    ) -> None:
        """Covers B49, B69."""
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "mybox", arch="amd64")
            spec = system.resolve_host(ctx, "mybox")
            if use_is_dir:
                (spec.prof_dir / "package.use").mkdir(parents=True, exist_ok=True)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                mix_ops.set_use_flags(ctx, spec, atom, first_flags, replace=False)
                mix_ops.set_use_flags(ctx, spec, atom, second_flags, replace=replace)

            # Single-write update must never emit spurious "Removed package.use" (B69)
            self.assertNotIn("Removed package.use", buf.getvalue())

            target = (spec.prof_dir / "package.use" / "90-host-mix") if use_is_dir else (spec.prof_dir / "package.use")
            entries = [l for l in system.read_entries(target) if l.split()[0] == atom]
            self.assertEqual(len(entries), 1)
            written_flags = entries[0].split()[1:]

            # Reference last-write-wins dedup by base flag
            oracle: dict[str, str] = {}
            seq = second_flags if replace else [*first_flags, *second_flags]
            for f in seq:
                oracle[f.lstrip("-")] = f
            self.assertEqual(written_flags, [oracle[k] for k in sorted(oracle)])

            # Adversarial atoms & USE_EXPAND flags rejected cleanly
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                mix_ops.set_use_flags(ctx, spec, bad_atom, ["vaapi"])
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                mix_ops.set_use_flags(ctx, spec, atom, [bad_flag])

    @property_test(
        examples=_examples(35),
        valid_spec=st_valid_port_spec(),
        invalid_spec=st_invalid_port_spec(),
        net_cfg=st_host_network_cfg(),
        has_extra_section=booleans(),
    )
    def test_p3_5_host_network_toml_roundtrip_and_port_validator(
        self,
        valid_spec: str,
        invalid_spec: str,
        net_cfg: dict,
        has_extra_section: bool,
    ) -> None:
        """Covers B77."""
        self.assertTrue(config.validate_port_spec(valid_spec), f"Rejected valid port spec: {valid_spec!r}")
        self.assertFalse(config.validate_port_spec(invalid_spec), f"Accepted invalid port spec: {invalid_spec!r}")

        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "mybox", arch="amd64")
            spec = system.resolve_host(ctx, "mybox")
            cfg_path = spec.host_dir / "host.toml"
            if has_extra_section:
                cfg_path.write_text('[custom]\nlabel = "keep-me"\ncount = 3\n', encoding="utf-8")

            with contextlib.redirect_stdout(io.StringIO()):
                mix_ops.write_host_network_config(
                    ctx,
                    spec,
                    ssh_port=net_cfg["ssh_port"],
                    open_tcp_ports=net_cfg["open_tcp_ports"],
                    open_udp_ports=net_cfg["open_udp_ports"],
                    forward_policy=net_cfg["forward_policy"],
                )

            all_defaults = (
                net_cfg["ssh_port"] == 22
                and not net_cfg["open_tcp_ports"]
                and not net_cfg["open_udp_ports"]
                and net_cfg["forward_policy"] == "drop"
            )
            if all_defaults and not has_extra_section:
                self.assertFalse(cfg_path.exists())
            else:
                reloaded = system.load_host_config(spec)
                if has_extra_section:
                    self.assertEqual(reloaded.get("custom"), {"label": "keep-me", "count": 3})
                net = reloaded.get("network", {})
                self.assertEqual(int(net.get("ssh_port", 22)), net_cfg["ssh_port"])
                self.assertEqual([str(p) for p in net.get("open_tcp_ports", [])], net_cfg["open_tcp_ports"])
                self.assertEqual([str(p) for p in net.get("open_udp_ports", [])], net_cfg["open_udp_ports"])
                self.assertEqual(str(net.get("forward_policy", "drop")), net_cfg["forward_policy"])

                # Resetting all network fields removes host.toml iff no extra section
                with contextlib.redirect_stdout(io.StringIO()):
                    mix_ops.write_host_network_config(
                        ctx, spec, ssh_port=22, open_tcp_ports=[], open_udp_ports=[], forward_policy="drop"
                    )
                self.assertEqual(cfg_path.exists(), has_extra_section)

    @property_test(
        examples=_examples(25),
        prof_pkgs=sets(st_portage_atom(), min_size=1, max_size=4),
        adhoc_pkgs=sets(st_portage_atom(), min_size=0, max_size=4),
        cross_pkgs=sets(sampled_from(("cross-aarch64-unknown-linux-gnu/gcc", "cross-riscv64-unknown-linux-gnu/binutils")), min_size=0, max_size=2),
    )
    def test_p3_6_adopt_excludes_crossdev_and_deselects_world(
        self,
        prof_pkgs: set[str],
        adhoc_pkgs: set[str],
        cross_pkgs: set[str],
    ) -> None:
        """Covers B50."""
        world = prof_pkgs | adhoc_pkgs | cross_pkgs
        expected_adopt = sorted(p for p in (world - prof_pkgs) if not p.startswith("cross-"))

        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "mybox", arch="amd64")
            parser = cli.build_parser()
            args = cli.parse_cli_args(parser, ["--host", "mybox", "mix", "adopt", "--all", "--apply"])
            calls: list[list[str]] = []
            with (
                mock.patch.object(portage, "load_profile_and_world", return_value=(prof_pkgs, world, [])),
                mock.patch.object(portage, "apply_portage", return_value=True),
                mock.patch.object(system, "run", side_effect=lambda cmd, **_kw: calls.append(cmd)),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                mix.cmd_mix(ctx, args)

            _, atoms = mix_ops.read_packages_file(ctx.garden_root / "profiles" / "hosts" / "mybox" / "packages")
            for c in cross_pkgs:
                self.assertNotIn(c, atoms)
            self.assertEqual(sorted(atoms), expected_adopt)
            if expected_adopt:
                self.assertIn(["emerge", "--deselect=y", *expected_adopt], calls)
            else:
                self.assertEqual(calls, [])

    def test_p3_7_host_draft_state_machine(self) -> None:
        """Stateful `HostDraft` model test covering B54, B55, B56, B57, B58, B67, B68, B69, B77, B82."""

        class _HostDraftMachine(RuleBasedStateMachine):
            def setup(self, rng: random.Random) -> None:
                self._tmp = tempfile.TemporaryDirectory()
                base = Path(self._tmp.name)
                self.ctx = make_host_ctx(base, "mybox", arch="amd64", split=True)
                self.spec = system.resolve_host(self.ctx, "mybox")
                (self.spec.prof_dir / "package.use").write_text("media-video/mpv dvd\n", encoding="utf-8")
                (self.spec.host_dir / "repos.conf").mkdir(parents=True, exist_ok=True)
                (self.spec.host_dir / "repos.conf" / "hgov.conf").write_text(
                    "[hgov]\nlocation = /var/db/repos/hgov\nsync-type = mercurial\nsync-uri = https://hg.example.com/hgov\n",
                    encoding="utf-8",
                )
                self.disk_before = _tree_digest(self.ctx.garden_root)
                self.draft = draft_lib.HostDraft.load(self.ctx, self.spec)

            def teardown(self) -> None:
                self._tmp.cleanup()

            @rule(m=sampled_from(("base", "tools", "dev", "hardening", "containers", "tsshd")))
            def toggle_mixin(self, m: str) -> None:
                # Verify double-toggle involution & exact order preservation (B54)
                before_mixins = list(self.draft.mixins)
                self.draft.toggle_mixin(m)
                self.draft.toggle_mixin(m)
                assert self.draft.mixins == before_mixins, f"toggle_mixin({m}) broke order: {before_mixins} -> {self.draft.mixins}"
                self.draft.toggle_mixin(m)

            @rule(atom=sampled_from(("app-misc/fastfetch", "app-misc/neovim", "app-misc/foo::custom")))
            def add_host_pkg(self, atom: str) -> None:
                ok, _ = self.draft.add_host_package(atom)
                assert ok

            @rule(atom=sampled_from(("media-video/mpv", "app-misc/mc")), flags=st_use_flag_list(min_size=1, max_size=3), replace=booleans())
            def edit_use(self, atom: str, flags: list[str], replace: bool) -> None:
                ok, _ = self.draft.set_use_flags(atom, " ".join(flags), replace=replace)
                assert ok

            @rule(atom=sampled_from(("media-video/mpv", "app-misc/mc")))
            def clear_use_via_replace(self, atom: str) -> None:
                ok, _ = self.draft.set_use_flags(atom, "", replace=True)
                assert ok
                assert atom not in self.draft.use_rules

            @rule(unit=sampled_from(("docker.service", "sshd.service", "gpg-agent.socket")), is_user=booleans())
            def toggle_unmanaged_service_reversible(self, unit: str, is_user: bool) -> None:
                # Unmanaged unit not yet overridden: double toggle returns to exact prior state (B56)
                host_map = self.draft.user_services if is_user else self.draft.services
                eff = self.draft.effective_services(user=is_user)
                if unit not in eff and unit not in host_map:
                    snap_diff = self.draft.diff_lines()
                    self.draft.toggle_service(unit, user=is_user)
                    self.draft.toggle_service(unit, user=is_user)
                    assert unit not in host_map, f"Double-toggle unmanaged {unit} leaked override: {host_map}"
                    assert self.draft.diff_lines() == snap_diff
                self.draft.toggle_service(unit, user=is_user)

            @rule(port=st_valid_port())
            def set_ssh_port(self, port: int) -> None:
                ok, _ = self.draft.set_ssh_port(str(port))
                assert ok

            @rule(proto=sampled_from(("tcp", "udp")), ports=lists(st_valid_port_spec(), min_size=0, max_size=3))
            def set_ports(self, proto: str, ports: list[str]) -> None:
                ok, _ = self.draft.set_open_ports(proto, ", ".join(ports))
                assert ok

            @rule()
            def toggle_fwd(self) -> None:
                self.draft.toggle_forward_policy()

            @rule()
            def toggle_custom_overlay_reversible(self) -> None:
                # Toggling custom orig_overlay off & back on preserves mercurial sync_type (B57, B67)
                before = dict(self.draft.overlays)
                self.draft.toggle_overlay("hgov", {})
                self.draft.toggle_overlay("hgov", {})
                assert self.draft.overlays == before

            @rule()
            def reject_reserved_overlay(self) -> None:
                for res in self.ctx.reserved_repos:
                    ok, _ = self.draft.add_overlay(res, "git", "https://example.com/bad.git")
                    assert not ok, f"Accepted reserved repo {res!r}"

            @invariant()
            def discard_purity_and_sync_type(self) -> None:
                # Zero disk writes before commit() (B55)
                assert _tree_digest(self.ctx.garden_root) == self.disk_before
                # Non-git sync_type preserved in baseline (B67)
                assert self.draft.orig_overlays["hgov"] == ("mercurial", "https://hg.example.com/hgov")

        run_state_machine(_HostDraftMachine, examples=_examples(20), max_steps=16, seed=3701)

        # Verify commit() -> reload round-trip, single-write USE & strict lint (B69, B77)
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "mybox", arch="amd64", split=True)
            spec = system.resolve_host(ctx, "mybox")
            (spec.prof_dir / "package.use").write_text("media-video/mpv dvd\n", encoding="utf-8")
            d = draft_lib.HostDraft.load(ctx, spec)
            d.toggle_mixin("dev")
            d.set_use_flags("media-video/mpv", "vaapi -dvd", replace=True)
            d.toggle_service("docker.service")
            d.toggle_service("gpg-agent.socket", user=True)
            d.set_ssh_port("2222")
            d.set_open_ports("tcp", "80, 443")
            d.toggle_forward_policy()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                d.commit(ctx, spec)
            self.assertNotIn("Removed package.use", buf.getvalue())
            reloaded = draft_lib.HostDraft.load(ctx, system.resolve_host(ctx, "mybox"))
            self.assertEqual(reloaded.diff_lines(), [])
            self.assertEqual(reloaded.use_rules["media-video/mpv"], ["-dvd", "vaapi"])
            self.assertEqual(reloaded.ssh_port, 2222)
            with mock.patch.object(config, "INIT_PRESETS", {}):
                self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])


if __name__ == "__main__":
    unittest.main()
