"""Property-based tests for 4-layer /etc merge, ownership GC, hooks, services, eselect, kernel & templates.

Covers historical bugs: B04, B05, B06, B07, B08, B09, B10, B11, B20, B30, B36, B37, B38, B39,
B63, B64, B65, B70, B72, B77.
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from locezos import cli, config, layers, mix_ops, mixins, packages, portage, system
from locezos.context import Context, HostSpec

from helpers import make_temp_repo
from prop_engine import (
    booleans,
    lists,
    property_test,
    sampled_from,
    sets,
    tuples,
)
from prop_strategies import (
    st_etc_layer_files,
    st_etc_rel_path,
    st_host_network_cfg,
    st_systemctl_show_case,
    st_systemd_unit,
)


def _examples(default: int) -> int:
    raw = os.environ.get("LOCEZOS_PROP_EXAMPLES", "").strip()
    return max(1, int(raw)) if raw.isdigit() and int(raw) > 0 else default


def _cmd_fn(name: str):
    return getattr(layers, name, None) or getattr(cli, name)


class TestPropLayersEtcAndServices(unittest.TestCase):
    """P2.1–P2.6: /etc layering, GC manifest safety, hook validation, services, kernel FSM & templates."""

    @property_test(
        examples=_examples(30),
        fw_files=st_etc_layer_files(),
        mixin_files=st_etc_layer_files(),
        g_common_files=st_etc_layer_files(),
        host_files=st_etc_layer_files(),
        shadow_tmpl=booleans(),
    )
    def test_p2_1_four_layer_etc_precedence_modes_and_tmpl_shadowing(
        self,
        fw_files: dict[str, tuple[str, int]],
        mixin_files: dict[str, tuple[str, int]],
        g_common_files: dict[str, tuple[str, int]],
        host_files: dict[str, tuple[str, int]],
        shadow_tmpl: bool,
    ) -> None:
        """Covers B04, B06, B09, B65, B70."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fw = make_temp_repo(base / "locezos")
            garden = make_temp_repo(base / "garden", repo_name="garden", with_mixins=False)
            mdir = fw / "profiles" / "mixins" / "base"
            hdir = garden / "hosts" / "box"
            pdir = garden / "profiles" / "hosts" / "box"
            hdir.mkdir(parents=True)
            pdir.mkdir(parents=True)
            (pdir / "parent").write_text("locezos:mixins/base\n", encoding="utf-8")

            layer_roots = (
                (fw / "hosts" / "common" / "etc", fw_files),
                (mdir / "etc", mixin_files),
                (garden / "hosts" / "common" / "etc", g_common_files),
                (hdir / "etc", host_files),
            )
            oracle: dict[str, tuple[str, int]] = {}
            for root, fmap in layer_roots:
                for rel, (content, mode) in fmap.items():
                    p = root / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(content, encoding="utf-8")
                    # Match current desired_mode contract (0o755 if +x else 0o644)
                    eff_mode = 0o755 if (mode & 0o111) else 0o644
                    p.chmod(eff_mode)
                    oracle[rel] = (content, eff_mode)

            # Mixin .tmpl file optionally shadowed by static host file
            tmpl_src = mdir / "etc" / "rendered.conf.tmpl"
            tmpl_src.parent.mkdir(parents=True, exist_ok=True)
            tmpl_src.write_text("host=$host\n", encoding="utf-8")
            tmpl_src.chmod(0o644)
            if shadow_tmpl:
                static_host = hdir / "etc" / "rendered.conf"
                static_host.parent.mkdir(parents=True, exist_ok=True)
                static_host.write_text("static-override\n", encoding="utf-8")
                static_host.chmod(0o644)

            ctx = Context(fw, garden)
            spec = system.resolve_host(ctx, "box")
            etc_map = system.collect_etc_map(spec)

            # 4-layer precedence oracle
            for rel, (exp_content, exp_mode) in oracle.items():
                self.assertIn(Path(rel), etc_map)
                src = etc_map[Path(rel)]
                self.assertEqual(src.read_text(encoding="utf-8"), exp_content)
                self.assertEqual(system.desired_mode(src), exp_mode)

            # .tmpl stripped in collect_etc_map AND collect_mixin_details (B70)
            self.assertIn(Path("rendered.conf"), etc_map)
            self.assertNotIn(Path("rendered.conf.tmpl"), etc_map)
            if shadow_tmpl:
                self.assertEqual(system.read_etc_content(ctx, spec, etc_map[Path("rendered.conf")]), b"static-override\n")
            else:
                self.assertEqual(system.read_etc_content(ctx, spec, etc_map[Path("rendered.conf")]), b"host=box\n")

            minfo = mixins.discover_mixins(ctx)["base"]
            details = mix_ops.collect_mixin_details(ctx, minfo)
            self.assertIn("/etc/rendered.conf", details["etc"])
            self.assertTrue(all(not e.endswith(".tmpl") for e in details["etc"]))

            # Mode drift triggers UPDATE even when file bytes match (B06)
            etc_root = base / "live_etc"
            etc_root.mkdir()
            for rel, src in etc_map.items():
                dst = etc_root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(system.read_etc_content(ctx, spec, src))
                dst.chmod(system.desired_mode(src))
            self.assertEqual(layers.plan_etc(ctx, spec, etc_root=etc_root), [])

            target_dst = etc_root / "rendered.conf"
            target_dst.chmod(0o755)
            diffs = layers.plan_etc(ctx, spec, etc_root=etc_root)
            self.assertEqual([(d.action, d.dst) for d in diffs], [("UPDATE", target_dst)])

    @property_test(
        examples=_examples(30),
        untouched_orphans=sets(sampled_from(("old1.conf", "sub/old2.conf", "old3.conf")), min_size=0, max_size=3),
        edited_orphans=sets(sampled_from(("ed1.conf", "sub/ed2.conf")), min_size=0, max_size=2),
        unmanaged=sets(sampled_from(("fstab", "passwd", "custom/local.conf")), min_size=1, max_size=3),
    )
    def test_p2_2_etc_gc_manifest_safety_and_diff_parity(
        self,
        untouched_orphans: set[str],
        edited_orphans: set[str],
        unmanaged: set[str],
    ) -> None:
        """Covers B63, B72."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = make_temp_repo(base / "locezos")
            etc_root = base / "etc"
            etc_root.mkdir()
            manifest = base / "managed-etc.json"

            prof = repo / "profiles" / "hosts" / "box"
            host = repo / "hosts" / "box"
            prof.mkdir(parents=True)
            host.mkdir(parents=True)
            (prof / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\n../../mixins/base\n", encoding="utf-8")
            (host / "etc").mkdir()
            kept_file = host / "etc" / "kept.conf"
            kept_file.write_text("active=1\n", encoding="utf-8")
            kept_file.chmod(0o644)

            live_kept = etc_root / "kept.conf"
            live_kept.write_bytes(kept_file.read_bytes())
            live_kept.chmod(0o644)

            hashes: dict[str, str] = {"kept.conf": layers._sha256_bytes(b"active=1\n")}
            for rel in untouched_orphans:
                data = f"orig-{rel}\n".encode()
                dst = etc_root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
                dst.chmod(0o644)
                hashes[rel] = layers._sha256_bytes(data)

            for rel in edited_orphans:
                orig = f"orig-{rel}\n".encode()
                dst = etc_root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(b"# hand edited\n")
                dst.chmod(0o644)
                hashes[rel] = layers._sha256_bytes(orig)

            for rel in unmanaged:
                dst = etc_root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text("# unmanaged\n", encoding="utf-8")
                dst.chmod(0o644)

            layers.save_etc_manifest(manifest, hashes, sudo=False)
            ctx = Context(repo, repo, etc_manifest_path=manifest, portage_dst=base / "portage")
            spec = system.resolve_host(ctx, "box")

            planned = {
                ch.dst.relative_to(etc_root).as_posix(): ch.action
                for ch in layers.plan_etc(ctx, spec, etc_root=etc_root)
            }
            for rel in untouched_orphans:
                self.assertEqual(planned.get(rel), "PRUNE")
            for rel in edited_orphans:
                self.assertEqual(planned.get(rel), "KEEP_MODIFIED")
            for rel in unmanaged:
                self.assertNotIn(rel, planned)

            # KEEP_MODIFIED never counts toward drift in collect_card_data
            with (
                mock.patch.object(layers, "plan_etc", return_value=layers.plan_etc(ctx, spec, etc_root=etc_root)),
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, set(), [])),
                mock.patch.object(portage, "plan_portage", return_value=[]),
            ):
                card = layers.collect_card_data(ctx, "box")
                self.assertEqual(card["drift"]["etc"], len(untouched_orphans))

                # `bloom etc --dry-run --diff` and internal cmd_diff both report [PRUNE] and [KEEP] (B72)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    _cmd_fn("cmd_diff")(ctx, argparse.Namespace(host="box", scope="etc"))
                out = buf.getvalue()
                if untouched_orphans:
                    self.assertIn("[PRUNE]", out)
                if edited_orphans:
                    self.assertIn("[KEEP]", out)

                buf2 = io.StringIO()
                with contextlib.redirect_stdout(buf2):
                    packages.cmd_bloom(ctx, cli.parse_cli_args(cli.build_parser(), ["--host", "box", "bloom", "etc", "--dry-run", "--diff"]))
                out2 = buf2.getvalue()
                if untouched_orphans:
                    self.assertIn("[PRUNE]", out2)
                if edited_orphans:
                    self.assertIn("[KEEP]", out2)

    @property_test(
        examples=_examples(35),
        rels=lists(st_etc_rel_path(), min_size=1, max_size=10),
        validate_ok=booleans(),
        unit_active=booleans(),
    )
    def test_p2_3_etc_hooks_ordering_validation_gate_and_nft_prune(
        self,
        rels: list[Path],
        validate_ok: bool,
        unit_active: bool,
    ) -> None:
        """Covers B37, B38, B64."""
        hooks = layers.plan_etc_hooks(rels)
        names = [h.name for h in hooks]

        # Unique & strictly ordered as a subsequence of ETC_HOOK_RULES
        self.assertEqual(len(names), len(set(names)))
        canonical = [r.hook.name for r in layers.ETC_HOOK_RULES]
        positions = [canonical.index(n) for n in names]
        self.assertEqual(positions, sorted(positions))

        # Validation gate: failed validate_cmd or inactive unit NEVER triggers apply_cmd
        for hook in hooks:
            if hook.validate_cmd is None:
                continue
            calls: list[list[str]] = []

            def _fake_run(cmd, **_kw):
                calls.append(cmd)
                rc = 0 if (validate_ok or cmd != list(hook.validate_cmd)) else 1
                return mock.Mock(returncode=rc, stdout="", stderr="invalid config")

            unit_map = {}
            if hook.require_active_unit:
                unit_map[hook.require_active_unit] = ("enabled", unit_active, False)
            if hook.require_enabled_or_active_unit:
                unit_map[hook.require_enabled_or_active_unit] = (
                    "enabled" if unit_active else "disabled",
                    unit_active,
                    False,
                )

            with (
                mock.patch("shutil.which", return_value="/usr/bin/fake"),
                mock.patch.object(layers, "batch_systemd_query", return_value=unit_map),
                mock.patch.object(system, "run", side_effect=_fake_run),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                layers.run_etc_hooks([hook])

            if not unit_active:
                self.assertEqual(calls, [])
            elif not validate_ok:
                self.assertEqual(calls, [list(hook.validate_cmd)])
            else:
                self.assertEqual(calls, [list(hook.validate_cmd), list(hook.apply_cmd)])

        # B64: Pruning nftables.conf must NOT trigger nft -c -f /etc/nftables.conf
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = make_temp_repo(base / "locezos")
            pdir = repo / "profiles" / "hosts" / "box"
            hdir = repo / "hosts" / "box"
            pdir.mkdir(parents=True)
            hdir.mkdir(parents=True)
            (pdir / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\n../../mixins/base\n", encoding="utf-8")
            ctx = Context(repo, repo, etc_manifest_path=base / "managed-etc.json")
            spec = system.resolve_host(ctx, "box")

            prune_nft = [layers.EtcChange("PRUNE", Path("/etc/nftables.conf"), None, 0)]
            seen_hooks: list[list[str]] = []
            with (
                mock.patch.object(layers, "plan_etc", return_value=prune_nft),
                mock.patch.object(layers, "run_etc_hooks", side_effect=lambda hs: seen_hooks.append([h.name for h in hs])),
                mock.patch.object(layers, "save_etc_manifest"),
                mock.patch.object(system, "run"),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                layers.LAYER_MAP["etc"].reconcile(ctx, spec, dry_run=False)
            self.assertEqual(seen_hooks, [[]])

    @property_test(
        examples=_examples(35),
        show_case=st_systemctl_show_case(),
        mixin_svcs=lists(st_systemd_unit(allow_disable=True), min_size=0, max_size=4),
        host_svcs=lists(st_systemd_unit(allow_disable=True), min_size=0, max_size=4),
        is_user=booleans(),
    )
    def test_p2_4_services_merge_disable_failed_pending_and_show_parser(
        self,
        show_case: tuple[list[str], str, dict[str, tuple[str, bool, bool]]],
        mixin_svcs: list[str],
        host_svcs: list[str],
        is_user: bool,
    ) -> None:
        """Covers B05, B07, B10, B30, B36, B39."""
        units, raw_show, expected_show = show_case
        self.assertEqual(layers._parse_systemctl_show(raw_show, units), expected_show)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = make_temp_repo(base / "locezos")
            fname = "user-services" if is_user else "services"
            mdir = repo / "profiles" / "mixins" / "base"
            hdir = repo / "hosts" / "box"
            pdir = repo / "profiles" / "hosts" / "box"
            hdir.mkdir(parents=True)
            pdir.mkdir(parents=True)
            (pdir / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\n../../mixins/base\n", encoding="utf-8")
            (mdir / fname).write_text("\n".join(mixin_svcs) + "\n", encoding="utf-8")
            (hdir / fname).write_text("\n".join(host_svcs) + "\n", encoding="utf-8")

            ctx = Context(repo, repo, etc_manifest_path=base / "managed-etc.json")
            spec = system.resolve_host(ctx, "box")

            # Oracle: last entry across mixin -> host wins
            oracle: dict[str, bool] = {}
            for entry in (*mixin_svcs, *host_svcs):
                dis = entry.startswith("-")
                oracle[entry[1:] if dis else entry] = dis
            self.assertEqual(dict(system.collect_service_entries(spec, fname)), oracle)

            # Reconcile semantics: not-found enabled = PENDING (never enabled); failed = is_failed;
            # user enable uses --now while system enable does not; disable uses --now except for remote-transport units
            qmap: dict[str, tuple[str, bool, bool]] = {}
            for idx, (u, dis) in enumerate(oracle.items()):
                if idx % 3 == 0:
                    qmap[u] = ("enabled", False, True)   # failed runtime unit
                elif idx % 3 == 1:
                    qmap[u] = ("not-found", False, False)
                else:
                    qmap[u] = ("enabled", True, False) if dis else ("disabled", False, False)

            calls: list[list[str]] = []
            with (
                mock.patch.object(layers, "batch_systemd_query", return_value=qmap),
                mock.patch.object(system, "run", side_effect=lambda cmd, **_kw: calls.append(cmd)),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                rows = layers.inspect_services(spec, ctx=ctx)
                for r in rows:
                    if not r.want_disable and qmap[r.unit][0] == "enabled" and qmap[r.unit][2]:
                        self.assertTrue(r.is_failed)
                layers.LAYER_MAP["services"].reconcile(ctx, spec, dry_run=False)

            for cmd in calls:
                if "enable" in cmd:
                    # Must never pass not-found units to enable (B36)
                    for u in cmd:
                        if u in qmap:
                            self.assertNotEqual(qmap[u][0], "not-found")
                    if is_user:
                        self.assertIn("--user", cmd)
                        self.assertIn("--now", cmd)
                    else:
                        self.assertNotIn("--user", cmd)
                        self.assertNotIn("--now", cmd)
                if "disable" in cmd:
                    dis_units = cmd[cmd.index("--") + 1 :] if "--" in cmd else []
                    self.assertTrue(dis_units)
                    if any(layers._is_remote_transport(u) for u in dis_units):
                        self.assertTrue(all(layers._is_remote_transport(u) for u in dis_units))
                        self.assertNotIn("--now", cmd)
                    else:
                        self.assertIn("--now", cmd)

    @property_test(
        examples=_examples(40),
        repo_exists=booleans(),
        linux_exists=booleans(),
        dotcfg_exists=booleans(),
        dotcfg_matches=booleans(),
        proc_exists=booleans(),
        proc_matches=booleans(),
        explicit=booleans(),
        dry_run=booleans(),
        ws_pad=sampled_from(("", "  ", "\t", " \n ")),
    )
    def test_p2_5_eselect_parsing_and_kernel_anti_clobber_fsm(
        self,
        repo_exists: bool,
        linux_exists: bool,
        dotcfg_exists: bool,
        dotcfg_matches: bool,
        proc_exists: bool,
        proc_matches: bool,
        explicit: bool,
        dry_run: bool,
        ws_pad: str,
    ) -> None:
        """Covers B08, B11."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            hdir = base / "host"
            pdir = base / "prof"
            hdir.mkdir()
            pdir.mkdir()
            linux_dir = base / "usr_src_linux"
            dotcfg = linux_dir / ".config"
            proc_gz = base / "config.gz"

            if repo_exists:
                (hdir / "kernel").mkdir()
                (hdir / "kernel" / "config").write_text("CONFIG_A=y\n", encoding="utf-8")
            if linux_exists:
                linux_dir.mkdir()
                if dotcfg_exists:
                    dotcfg.write_text("CONFIG_A=y\n" if dotcfg_matches else "CONFIG_A=n\n", encoding="utf-8")
            if proc_exists:
                with gzip.open(proc_gz, "wt", encoding="utf-8") as fh:
                    fh.write("CONFIG_A=y\n" if proc_matches else "CONFIG_A=n\n")

            ctx = Context(base, base, kernel_link=linux_dir, kernel_dotconfig=dotcfg, proc_config_gz=proc_gz)
            spec = HostSpec("box", hdir, pdir, ())
            ks = layers.inspect_kernel(ctx, spec)

            # Exact 5-state FSM oracle
            if not repo_exists:
                exp_state = "NONE"
            elif linux_exists and not dotcfg_exists:
                exp_state = "SEED"
            elif linux_exists and dotcfg_exists:
                exp_state = "OK" if dotcfg_matches else "DIFF"
            elif proc_exists:
                exp_state = "OK" if proc_matches else "DIFF"
            else:
                exp_state = "NO_LIVE"
            self.assertEqual(ks.state, exp_state)

            calls: list[list[str]] = []
            with (
                mock.patch.object(system, "run", side_effect=lambda cmd, **_kw: calls.append(cmd)),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                layers.LAYER_MAP["kernel"].reconcile(ctx, spec, dry_run=dry_run, explicit=explicit)

            # Anti-clobber invariant (B11)
            if dry_run or exp_state in ("NONE", "OK", "NO_LIVE") or (exp_state == "DIFF" and not explicit) or (explicit and not linux_exists):
                self.assertEqual(calls, [], f"Unexpected kernel overwrite for state={exp_state}, explicit={explicit}, dry={dry_run}")
            else:
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][0], "install")

            # eselect whitespace stripping (B08)
            (hdir / "eselect").write_text("pinentry pinentry-qt6\n", encoding="utf-8")
            with mock.patch.object(system, "run", return_value=mock.Mock(stdout=f"{ws_pad}pinentry-qt6{ws_pad}\n")):
                es = layers.inspect_eselect(spec)
            self.assertEqual(len(es), 1)
            self.assertTrue(es[0].is_ok)

    @property_test(
        examples=_examples(35),
        net_cfg=st_host_network_cfg(),
        use_tsshd=booleans(),
        use_containers=booleans(),
    )
    def test_p2_6_network_template_rendering_totality_and_precedence(
        self,
        net_cfg: dict,
        use_tsshd: bool,
        use_containers: bool,
    ) -> None:
        """Covers B20, B65, B77."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_temp_repo(Path(tmp))
            ctx = Context(repo, repo)
            pdir = repo / "profiles" / "hosts" / "edge"
            hdir = repo / "hosts" / "edge"
            pdir.mkdir(parents=True)
            hdir.mkdir(parents=True)

            parents = ["gentoo:default/linux/amd64/23.0/systemd", "../../mixins/hardening"]
            if use_tsshd:
                parents.append("../../mixins/tsshd")
            if use_containers:
                parents.append("../../mixins/containers")
            (pdir / "parent").write_text("\n".join(parents) + "\n", encoding="utf-8")

            toml_lines = ["[network]", f"ssh_port = {net_cfg['ssh_port']}"]
            if net_cfg["open_tcp_ports"]:
                vals = ", ".join(p if p.isdigit() else f'"{p}"' for p in net_cfg["open_tcp_ports"])
                toml_lines.append(f"open_tcp_ports = [{vals}]")
            if net_cfg["open_udp_ports"]:
                vals = ", ".join(p if p.isdigit() else f'"{p}"' for p in net_cfg["open_udp_ports"])
                toml_lines.append(f"open_udp_ports = [{vals}]")
            if net_cfg["explicit_fwd"]:
                toml_lines.append(f'forward_policy = "{net_cfg["forward_policy"]}"')
            (hdir / "host.toml").write_text("\n".join(toml_lines) + "\n", encoding="utf-8")

            spec = system.resolve_host(ctx, "edge")
            tvars = system.build_etc_template_vars(ctx, spec)
            etc_map = system.collect_etc_map(spec)

            # ssh_port == 22 emits empty sshd_port_line; custom port emits Port <N>
            if net_cfg["ssh_port"] == 22:
                self.assertEqual(tvars["sshd_port_line"], "")
            else:
                self.assertEqual(tvars["sshd_port_line"], f"\nPort {net_cfg['ssh_port']}")

            # TCP port list starts with ssh_port and has no duplicates
            tcp_list = [t.strip() for t in tvars["tcp_ports"].split(",")]
            self.assertEqual(tcp_list[0], str(net_cfg["ssh_port"]))
            self.assertEqual(len(tcp_list), len(set(tcp_list)))

            # Explicit host.toml forward_policy beats mixin; otherwise containers sets accept
            expected_fwd = net_cfg["forward_policy"] if net_cfg["explicit_fwd"] else ("accept" if use_containers else "drop")
            self.assertEqual(tvars["fwd_policy"], expected_fwd)

            # All 3 hardening templates render cleanly with zero unresolved placeholders
            nft = system.read_etc_content(ctx, spec, etc_map[Path("nftables.conf")], tvars).decode("utf-8")
            sshd = system.read_etc_content(ctx, spec, etc_map[Path("ssh/sshd_config.d/90-locezos-hardening.conf")], tvars).decode("utf-8")
            f2b = system.read_etc_content(ctx, spec, etc_map[Path("fail2ban/jail.d/10-sshd.local")], tvars).decode("utf-8")
            self.assertNotIn("$", nft)
            self.assertNotIn("$", sshd)
            self.assertNotIn("$", f2b)
            self.assertIn(f"policy {expected_fwd};", nft)
            self.assertIn(f"port = {net_cfg['ssh_port']}", f2b)
            if use_tsshd:
                self.assertIn("udp dport 61001-61999 accept", nft)


if __name__ == "__main__":
    unittest.main()
