"""Property-based tests for Portage profiles, strict TOML lint, mixin chains, sync & XML/IUSE.

Covers historical bugs: B01, B02, B03, B15, B16, B27, B28, B29, B34, B35, B40, B45, B48, B51,
B75, B79, B80, B83, B84.
"""

from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from locezos import config, mix_ops, mixins, packages, portage, system
from locezos.context import Context

from prop_engine import (
    booleans,
    dicts,
    integers,
    lists,
    one_of,
    property_test,
    sampled_from,
    text,
    tuples,
)
from prop_strategies import (
    SAMPLE_USE_EXPAND_PREFIXES,
    materialize_repo_graph,
    st_garden_toml_host_entry,
    st_hardware_predicate,
    st_host_name,
    st_invalid_port_spec,
    st_invalid_toml_text,
    st_iuse_tokens,
    st_make_defaults_text,
    st_metadata_xml_case,
    st_mixin_graph,
    st_portage_atom,
    st_repo_name,
    st_repositories_xml,
)


def _examples(default: int) -> int:
    raw = os.environ.get("LOCEZOS_PROP_EXAMPLES", "").strip()
    return max(1, int(raw)) if raw.isdigit() and int(raw) > 0 else default


class TestPropProfilesAndLint(unittest.TestCase):
    """P1.1–P1.7: Profile syntax, TOML schemas, mixin DFS, dir sync, binpkg/cfg, IUSE & overlay XML."""

    @property_test(
        examples=_examples(25),
        spec=st_mixin_graph(allow_cycles=False, split_garden=False),
        md_valid=st_make_defaults_text(valid=True),
        violation=sampled_from((
            "wildcard_use",
            "use_expand_colon",
            "packages_dir",
            "unsorted_pkgs",
            "dup_pkg",
            "bad_make_defaults",
            "uncommented_kw",
            "dangling_parent",
            "unregistered_mixin",
        )),
    )
    def test_p1_1_lint_profile_syntax_sound_and_complete(self, spec, md_valid: str, violation: str) -> None:
        """Covers B01, B02, B03, B15, B28, B29."""
        with tempfile.TemporaryDirectory() as tmp:
            ctx = materialize_repo_graph(spec, Path(tmp))
            fw = ctx.framework_root
            first_m = fw / "profiles" / "mixins" / spec.upstream_mixins[0].name
            (first_m / "make.defaults").write_text(md_valid, encoding="utf-8")

            # Clean generated repo (with valid single/multiline make.defaults) must pass lint
            with mock.patch.object(config, "INIT_PRESETS", {}):
                clean = mixins.lint_repo(ctx, fw, is_upstream=True)
                self.assertEqual(clean, [], f"False-positive lint on clean repo: {clean}")

                # Inject targeted syntax violation and assert exact severity detection
                if violation == "wildcard_use":
                    (first_m / "package.use").write_text("*/* foo\n", encoding="utf-8")
                    expected_sev, needle = "ERROR", "*/*"
                elif violation == "use_expand_colon":
                    (first_m / "package.use").write_text("app-misc/foo VIDEO_CARDS: amdgpu\n", encoding="utf-8")
                    expected_sev, needle = "ERROR", "USE_EXPAND:"
                elif violation == "packages_dir":
                    p = first_m / "packages"
                    if p.is_file():
                        p.unlink()
                    p.mkdir(exist_ok=True)
                    expected_sev, needle = "ERROR", "single file"
                elif violation == "unsorted_pkgs":
                    (first_m / "packages").write_text("sys-apps/zzz\napp-misc/aaa\n", encoding="utf-8")
                    expected_sev, needle = "WARN", "alphabetically sorted"
                elif violation == "dup_pkg":
                    (first_m / "packages").write_text("app-misc/aaa\napp-misc/aaa\n", encoding="utf-8")
                    expected_sev, needle = "ERROR", "duplicate package atom"
                elif violation == "bad_make_defaults":
                    (first_m / "make.defaults").write_text('*/* CPU_FLAGS_X86="aes"\n', encoding="utf-8")
                    expected_sev, needle = "ERROR", "make.defaults"
                elif violation == "uncommented_kw":
                    (first_m / "package.accept_keywords").write_text("app-misc/foo ~amd64\n", encoding="utf-8")
                    expected_sev, needle = "WARN", "'#' comment"
                elif violation == "dangling_parent":
                    (first_m / "parent").write_text("../../mixins/does_not_exist\n", encoding="utf-8")
                    expected_sev, needle = "ERROR", "does not exist"
                else:
                    (fw / "profiles" / "mixins" / "ghost_unregistered").mkdir(parents=True, exist_ok=True)
                    expected_sev, needle = "ERROR", "missing from profiles/mixins.toml"

                issues = mixins.lint_repo(ctx, fw, is_upstream=True)
                self.assertTrue(
                    any(sev == expected_sev and needle in msg for sev, _, msg in issues),
                    f"Violation {violation!r} missed; got {issues}",
                )

    @property_test(
        examples=_examples(30),
        bad_toml=st_invalid_toml_text(),
        bad_garden_entry=st_garden_toml_host_entry(valid=False),
        bad_port=st_invalid_port_spec(),
        bad_hw_pred=st_hardware_predicate(valid=False),
        host=st_host_name(valid=True),
    )
    def test_p1_2_strict_toml_schemas_and_bool_port_rejection(
        self,
        bad_toml: str,
        bad_garden_entry: dict,
        bad_port: str,
        bad_hw_pred: str,
        host: str,
    ) -> None:
        """Covers B75, B83, B84."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "profiles" / "mixins" / "base").mkdir(parents=True)
            (root / "profiles" / "repo_name").write_text("locezos\n", encoding="utf-8")
            (root / "profiles" / "mixins.toml").write_text(
                '[base]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Base"\n',
                encoding="utf-8",
            )
            ctx = Context(root, root)

            # 1) Corrupt TOML exits cleanly via ui.die (SystemExit(1)), never raw TOMLDecodeError
            corrupt_path = root / "corrupt.toml"
            corrupt_path.write_text(bad_toml, encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
                system.load_toml(corrupt_path)
            self.assertEqual(cm.exception.code, 1)
            self.assertIn("invalid TOML syntax", err.getvalue())

            # 2) host.toml bool ssh_port & invalid port spec / typo key rejected as ERROR
            hdir = root / "hosts" / host
            hdir.mkdir(parents=True)
            (hdir / "host.toml").write_text(
                f'[network]\nssh_port = true\nopen_tcp_ports = [{bad_port!r}]\ntypo_key = 1\n',
                encoding="utf-8",
            )

            # 3) garden.toml bool port / out-of-range / unknown key rejected as ERROR
            g_lines = [f"[hosts.{host}]"]
            for k, v in bad_garden_entry.items():
                if isinstance(v, bool):
                    g_lines.append(f"{k} = {'true' if v else 'false'}")
                elif isinstance(v, int):
                    g_lines.append(f"{k} = {v}")
                else:
                    g_lines.append(f'{k} = "{v}"')
            (root / "garden.toml").write_text("\n".join(g_lines) + "\n", encoding="utf-8")

            # 4) hardware.toml unknown/malformed predicate rejected as ERROR
            (root / "profiles" / "hardware.toml").write_text(
                f'[bad_rule]\nwhen = [{bad_hw_pred!r}]\n',
                encoding="utf-8",
            )

            with mock.patch.object(config, "INIT_PRESETS", {}):
                issues = mixins.lint_repo(ctx, root, is_upstream=True)
            locs = {loc for sev, loc, _ in issues if sev == "ERROR"}
            self.assertTrue(any("host.toml" in l for l in locs), f"Missed host.toml errors: {issues}")
            self.assertTrue(any("garden.toml" in l for l in locs), f"Missed garden.toml errors: {issues}")
            self.assertTrue(any("hardware.toml" in l for l in locs), f"Missed hardware.toml errors: {issues}")

    @property_test(
        examples=_examples(25),
        spec=st_mixin_graph(allow_cycles=True),
        override_garden=booleans(),
    )
    def test_p1_3_mixin_chain_dfs_termination_and_garden_shadowing(self, spec, override_garden: bool) -> None:
        """Covers B27, B35."""
        with tempfile.TemporaryDirectory() as tmp:
            ctx = materialize_repo_graph(spec, Path(tmp))
            prof_dir = ctx.garden_root / "profiles" / "hosts" / spec.host_name
            chain = system.resolve_mixin_chain(ctx, prof_dir)

            # Always terminates, unique directories only
            self.assertEqual(len(chain), len(set(chain)))
            for mdir in chain:
                self.assertTrue(mdir.is_dir())

            # In split-garden mode, a garden mixin with same name shadows upstream
            if spec.split_garden and override_garden:
                target_name = spec.upstream_mixins[0].name
                g_mdir = ctx.garden_root / "profiles" / "mixins" / target_name
                g_mdir.mkdir(parents=True, exist_ok=True)
                discovered = mixins.discover_mixins(ctx)
                self.assertTrue(discovered[target_name].overrides_upstream)
                self.assertEqual(discovered[target_name].parent_ref, f"../../mixins/{target_name}")

    @property_test(
        examples=_examples(35),
        hi_files=dicts(
            sampled_from(("a.conf", "b.conf", "etc/ignored.conf", "cross-arm64", "clang.conf", "services", "sub/x.conf")),
            text("abc123", min_size=1, max_size=8),
            min_size=0,
            max_size=5,
        ),
        lo_files=dicts(
            sampled_from(("a.conf", "c.conf", "etc/low.conf", "mixins.toml", "sub/x.conf")),
            text("xyz789", min_size=1, max_size=8),
            min_size=0,
            max_size=4,
        ),
        dst_files=dicts(
            sampled_from(("a.conf", "stale.conf", "cross-arm64", "clang.conf", "etc/keep.conf", "sub/x.conf")),
            text("abcxyz", min_size=1, max_size=8),
            min_size=0,
            max_size=5,
        ),
    )
    def test_p1_4_plan_dir_sync_priority_and_exclude_invariance(
        self,
        hi_files: dict[str, str],
        lo_files: dict[str, str],
        dst_files: dict[str, str],
    ) -> None:
        """Covers B34, B40."""
        excludes = ("etc/", "cross-*", "clang.conf", "services", "mixins.toml")

        def _excluded(rel: str) -> bool:
            parts = Path(rel).parts
            name = Path(rel).name
            return (
                "etc" in parts
                or name.startswith("cross-")
                or name in ("clang.conf", "services", "mixins.toml")
            )

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            hi, lo, dst = base / "hi", base / "lo", base / "dst"
            for d, mapping in ((hi, hi_files), (lo, lo_files), (dst, dst_files)):
                d.mkdir(parents=True, exist_ok=True)
                for rel, content in mapping.items():
                    p = d / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(content, encoding="utf-8")

            got = portage._plan_dir_sync("sync", [hi, lo], dst, excludes=excludes)

            # Pure-set reference oracle (hi > lo; excluded ignored on both sides)
            wanted: dict[str, str] = {}
            for mapping in (hi_files, lo_files):
                for rel, content in mapping.items():
                    if not _excluded(rel) and rel not in wanted:
                        wanted[rel] = content
            existing = {rel: content for rel, content in dst_files.items() if not _excluded(rel)}

            expected: list[str] = []
            for rel in sorted(existing.keys() - wanted.keys()):
                expected.append(f"sync: [DELETE] {rel}")
            for rel in sorted(wanted.keys()):
                if rel not in existing:
                    expected.append(f"sync: [NEW]    {rel}")
                elif existing[rel] != wanted[rel]:
                    expected.append(f"sync: [UPDATE] {rel}")

            self.assertEqual(got, expected)

    @property_test(
        examples=_examples(30),
        has_binrepos=booleans(),
        has_gnupg=booleans(),
        cfg_files=lists(
            tuples(
                sampled_from(("package.use", "package.accept_keywords", "sub")),
                sampled_from(("._cfg0000_zz-autounmask", "._cfg0012_make.conf", "normal.conf", "._cfg99_short")),
            ),
            min_size=0,
            max_size=6,
            unique_by=lambda p: p,
        ),
    )
    def test_p1_5_binpkg_getuto_and_cfg_protect_detection(
        self,
        has_binrepos: bool,
        has_gnupg: bool,
        cfg_files: list[tuple[str, str]],
    ) -> None:
        """Covers B16, B48, B51."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fw = base / "locezos"
            (fw / "profiles" / "hosts" / "box").mkdir(parents=True)
            (fw / "profiles" / "repo_name").write_text("locezos\n", encoding="utf-8")
            (fw / "metadata").mkdir(parents=True)
            hdir = fw / "hosts" / "box"
            hdir.mkdir(parents=True)
            (fw / "hosts" / "common" / "repos.conf").mkdir(parents=True)
            if has_binrepos:
                (hdir / "binrepos.conf").mkdir(parents=True)
                (hdir / "binrepos.conf" / "gentoobinhost.conf").write_text("[g]\n", encoding="utf-8")

            pdst = base / "etc_portage"
            pdst.mkdir(parents=True)
            if has_gnupg:
                (pdst / "gnupg").mkdir(parents=True)

            expected_cfgs: list[str] = []
            for sub, fn in cfg_files:
                p = pdst / sub / fn
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("# test\n", encoding="utf-8")
                if config.CFG_PROTECT_RE.match(fn):
                    expected_cfgs.append(f"{sub}/{fn}")
            expected_cfgs.sort()

            ctx = Context(fw, fw, portage_dst=pdst, repo_dst=base / "var_repo")
            spec = system.resolve_host(ctx, "box")

            changes = portage.plan_portage(ctx, spec)
            has_init_hint = any("[INIT]" in c and "gnupg" in c for c in changes)
            self.assertEqual(has_init_hint, has_binrepos and not has_gnupg)

            found_cfgs = [p.as_posix() for p in system.scan_cfg_protect(pdst)]
            self.assertEqual(found_cfgs, expected_cfgs)

            # When emerge fails with pending cfg-protect files, run_weave prints dispatch-conf guidance
            if expected_cfgs:
                buf = io.StringIO()
                with (
                    mock.patch.object(portage, "apply_portage", return_value=False),
                    mock.patch.object(system, "run", return_value=subprocess.CompletedProcess(["emerge"], 1, "", "")),
                    contextlib.redirect_stdout(buf),
                    self.assertRaises(subprocess.CalledProcessError),
                ):
                    packages.run_weave(ctx, spec, scope="profile", dry_run=False)
                self.assertIn("dispatch-conf", buf.getvalue())

    @property_test(
        examples=_examples(30),
        meta_case=st_metadata_xml_case(),
        iuse_tokens=st_iuse_tokens(),
        use_visible=booleans(),
    )
    def test_p1_6_metadata_xml_and_iuse_filtering(
        self,
        meta_case: tuple[str, dict[str, str]],
        iuse_tokens: list[str],
        use_visible: bool,
    ) -> None:
        """Covers B79, B80."""
        xml_text, expected_meta = meta_case
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            meta_path = base / "gentoo" / "app-misc" / "demo" / "metadata.xml"
            meta_path.parent.mkdir(parents=True)
            meta_path.write_text(xml_text, encoding="utf-8")
            self.assertEqual(portage._parse_metadata_use_desc(meta_path), expected_meta)

            # Corrupt XML must return {} without crashing
            bad_xml = base / "bad.xml"
            bad_xml.write_text("<pkgmetadata><unclosed>", encoding="utf-8")
            self.assertEqual(portage._parse_metadata_use_desc(bad_xml), {})

            # Test query_package_use_flags via mocked portage API (also exercises match-all fallback)
            (base / "gentoo" / "profiles").mkdir(parents=True)
            (base / "gentoo" / "profiles" / "use.desc").write_text(
                "dvd - Global DVD desc\nvaapi - Global VAAPI desc\n",
                encoding="utf-8",
            )

            class _FakeRepo:
                def __init__(self, loc: Path) -> None:
                    self.location = str(loc)

            class _FakeDb:
                repositories = {"gentoo": _FakeRepo(base / "gentoo")}

                def xmatch(self, mode: str, atom: str):
                    if mode == "bestmatch-visible":
                        return "app-misc/demo-1.0" if use_visible else ""
                    return ["app-misc/demo-1.0"]

                def aux_get(self, cpv: str, keys: list[str]):
                    return [" ".join(iuse_tokens), "gentoo"]

            fake_portage = types.SimpleNamespace(
                config=lambda: {"USE_EXPAND": " ".join(p.upper() for p in SAMPLE_USE_EXPAND_PREFIXES)},
                db={"/": {"porttree": types.SimpleNamespace(dbapi=_FakeDb())}},
            )
            with (
                mock.patch.dict(sys.modules, {"portage": fake_portage}),
                mock.patch.object(portage, "_USE_DESC_CACHE", None),
            ):
                rows = portage.query_package_use_flags("app-misc/demo")

            names = [r[0] for r in rows]
            self.assertEqual(names, sorted(set(names)))
            exp_prefixes = tuple(f"{p}_" for p in SAMPLE_USE_EXPAND_PREFIXES)
            for name, _, desc in rows:
                self.assertFalse(name.startswith(("+", "-")), f"Unstripped prefix: {name}")
                self.assertFalse(name.startswith(exp_prefixes), f"USE_EXPAND leaked: {name}")
                if name in expected_meta:
                    self.assertEqual(desc, expected_meta[name])

    @property_test(
        examples=_examples(35),
        xml_case=st_repositories_xml(),
    )
    def test_p1_7_overlay_xml_source_priority_and_totality(
        self,
        xml_case: tuple[str, dict[str, tuple[str, str]]],
    ) -> None:
        """Covers B45."""
        xml_text, expected = xml_case
        entries = mix_ops.parse_overlay_entries(xml_text)
        self.assertEqual([e[0] for e in entries], sorted(expected.keys()))
        for name, (exp_type, exp_uri) in expected.items():
            self.assertEqual(mix_ops.parse_overlay_xml(xml_text, name), (exp_type, exp_uri))
        self.assertIsNone(mix_ops.parse_overlay_xml(xml_text, "definitely-absent-overlay"))

        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "repositories.xml"
            bad.write_text("<repositories><broken", encoding="utf-8")
            self.assertEqual(mix_ops.load_overlay_registry(cache_path=bad), [])


if __name__ == "__main__":
    unittest.main()
