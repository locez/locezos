"""Property-based tests for CLI `parse_cli_args`, multi-shell completions & TUI width/USE laws.

Covers historical bugs: B12, B32, B46, B53, B59, B78, B81, B82.
"""

from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from locezos import cli, completions, draft as draft_lib, portage, system

from helpers import make_host_ctx
from prop_engine import (
    booleans,
    integers,
    lists,
    property_test,
    sampled_from,
)
from prop_strategies import (
    SAMPLE_SHELLS,
    SAMPLE_USE_BASES,
    st_cmd_alias,
    st_completion_items,
    st_mix_use_argv,
    st_portage_atom,
    st_repo_name,
    st_unicode_tui_text,
)


def _examples(default: int) -> int:
    raw = os.environ.get("LOCEZOS_PROP_EXAMPLES", "").strip()
    return max(1, int(raw)) if raw.isdigit() and int(raw) > 0 else default


def _comp_mod():
    """Forward-compatible completion engine lookup (`complete_engine` -> `completions`)."""
    if hasattr(completions, "compute_completions"):
        return completions
    from locezos import complete_engine  # type: ignore[import-not-found]
    return complete_engine


def _tui_mod():
    """Forward-compatible TUI helper lookup (`mix_tui_modals` -> `mix_tui`)."""
    from locezos import mix_tui
    if hasattr(mix_tui, "clip") and hasattr(mix_tui, "cycle_use_override"):
        return mix_tui
    from locezos import mix_tui_modals  # type: ignore[import-not-found]
    return mix_tui_modals


def _disp_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


class TestPropCliCompletionsAndTui(unittest.TestCase):
    """P5.1–P5.3: Negative USE CLI parsing, Fish/Zsh/Bash completions & Unicode/3-cycle TUI laws."""

    @property_test(
        examples=_examples(50),
        case=st_mix_use_argv(),
        with_help=booleans(),
    )
    def test_p5_1_parse_cli_args_negative_use_flags_and_options(
        self,
        case: tuple[list[str], str, list[str]],
        with_help: bool,
    ) -> None:
        """Covers B46."""
        argv, atom, expected_flags = case
        parser = cli.build_parser(prog="locezos", brand="LocezOS")

        if with_help:
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm:
                cli.parse_cli_args(parser, [*argv, "--help"])
            self.assertEqual(cm.exception.code, 0)
            return

        ns = cli.parse_cli_args(parser, argv)
        self.assertEqual(ns.command, "mix")
        self.assertEqual(ns.mix_action, "use")
        self.assertEqual(ns.atom, atom)
        self.assertEqual(ns.flags, expected_flags)
        self.assertEqual(ns.apply, ("-a" in argv or "--apply" in argv))
        self.assertEqual(ns.yes, ("-y" in argv or "--yes" in argv))

    @property_test(
        examples=_examples(30),
        alias=st_cmd_alias(),
        shell=sampled_from(SAMPLE_SHELLS),
        items=st_completion_items(),
        used_flag=sampled_from(SAMPLE_USE_BASES),
        want_neg=booleans(),
    )
    def test_p5_2_complete_engine_and_shell_adapters_all_shells(
        self,
        alias: str,
        shell: str,
        items: list[tuple[str, str]],
        used_flag: str,
        want_neg: bool,
    ) -> None:
        """Covers B12, B32, B78, B81."""
        comp = _comp_mod()

        # 1) Shell adapter script structural invariants (B12, B32)
        script = completions.render_completions(shell, alias)
        self.assertIn(f"__complete {shell}", script)
        if shell == "fish":
            self.assertIn(f"complete -c {alias} -e", script)
        elif shell == "zsh":
            self.assertTrue(script.startswith(f"#compdef {alias}\n"))
            self.assertIn("${val//:/\\\\:}", script)
        else:
            self.assertIn(f"complete -F ", script)

        # 2) format_completions sanitization across fish/zsh/bash (B78)
        formatted = comp.format_completions(shell, items)
        out_lines = formatted.splitlines()
        self.assertEqual(len(out_lines), len(items))
        for line, (val, _desc) in zip(out_lines, items):
            if shell == "bash" or val == comp.FILE_DIRECTIVE:
                self.assertEqual(line, val)
                self.assertNotIn("\t", line)
            else:
                self.assertLessEqual(line.count("\t"), 1)
                self.assertTrue(line.startswith(val))

        # 3) Context-aware completions: mix add skips active mixins; mix use -<pfx> completes negated USE flags (B78, B81)
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "mybox", arch="amd64", split=True)
            add_vals = [
                v for v, _ in comp.compute_completions(
                    ["--host", "mybox", "mix", "add"], "",
                    framework_root=ctx.framework_root, garden_root=ctx.garden_root,
                )
            ]
            self.assertNotIn("base", add_vals)
            self.assertNotIn("tools", add_vals)
            self.assertIn("gaming", add_vals)

            fake_iuse = [(f, i % 2 == 0, f"Desc {f}") for i, f in enumerate(SAMPLE_USE_BASES[:8])]
            # Note: pass positive `used_flag` in prev_tokens so it's unambiguously in pos_args[1:]
            cur = f"-{SAMPLE_USE_BASES[0][:1]}" if want_neg else SAMPLE_USE_BASES[0][:1]
            with mock.patch.object(portage, "query_package_use_flags", return_value=fake_iuse):
                cands = comp.compute_completions(
                    ["mix", "use", "media-video/mpv", used_flag],
                    cur,
                    framework_root=ctx.framework_root,
                    garden_root=ctx.garden_root,
                )
            cand_vals = [v for v, _ in cands]
            # Already-specified base flag must not be re-suggested in either positive or negative form
            self.assertNotIn(used_flag, cand_vals)
            self.assertNotIn(f"-{used_flag}", cand_vals)
            for v in cand_vals:
                self.assertTrue(v.startswith(cur), f"Completion {v!r} does not match prefix {cur!r}")
            # Long option prefix '--' completes CLI options, never negated USE flags
            with mock.patch.object(portage, "query_package_use_flags", return_value=fake_iuse):
                long_vals = [v for v, _ in comp.compute_completions(["mix", "use", "media-video/mpv"], "--", framework_root=ctx.framework_root, garden_root=ctx.garden_root)]
            self.assertIn("--rm", long_vals)
            self.assertTrue(all(v.startswith("--") for v in long_vals))

    @property_test(
        examples=_examples(50),
        raw_text=st_unicode_tui_text(),
        max_cols=integers(0, 48),
        atom=st_portage_atom(),
        ov=st_repo_name(valid=True),
    )
    def test_p5_3_tui_width_use_cycle_and_search_query_laws(
        self,
        raw_text: str,
        max_cols: int,
        atom: str,
        ov: str,
    ) -> None:
        """Covers B53, B59, B82."""
        tui = _tui_mod()

        # 1) Unicode/CJK display-width & control-char sanitization laws (B53)
        clipped = tui.clip(raw_text, max_cols)
        self.assertLessEqual(_disp_width(clipped), max_cols)
        for ctrl in ("\n", "\r", "\t"):
            self.assertNotIn(ctrl, clipped)

        padded = tui.pad(raw_text, max_cols)
        self.assertEqual(_disp_width(padded), max_cols)

        # 2) Smart 3-state USE picker cycle laws (B82):
        #    (a) First Space tap ALWAYS flips away from ebuild default: f(None, d) is (not d)
        #    (b) Exact 3-cycle group law: f(f(f(x, d), d), d) is x
        for default_on in (True, False):
            self.assertIs(tui.cycle_use_override(None, default_on), not default_on)
            for state in (None, True, False):
                s1 = tui.cycle_use_override(state, default_on)
                s2 = tui.cycle_use_override(s1, default_on)
                s3 = tui.cycle_use_override(s2, default_on)
                self.assertEqual(len({state, s1, s2}), 3)
                self.assertIs(s3, state)

        # 3) Search query with `cat/pkg::overlay` strips `::` cleanly for search while preserving overlay in draft (B59)
        query = f"{atom}::{ov}"
        self.assertEqual(query.split("::", 1)[0], atom)
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "mybox", arch="amd64")
            d = draft_lib.HostDraft.load(ctx, system.resolve_host(ctx, "mybox"))
            ok, _ = d.add_host_package(query)
            self.assertTrue(ok)
            self.assertEqual(d.overlay_pkg_kw.get(atom), ov)


if __name__ == "__main__":
    unittest.main()
