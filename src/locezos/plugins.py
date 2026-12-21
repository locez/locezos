"""Git/kubectl-style external subcommand plugin discovery and execution.

Search priority:
  1. <garden>/plugins/<name>  (executable file)
  2. PATH executable named `<prog>-<name>` (or `locezos-<name>`)
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

from .context import Context


def _is_executable_file(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def discover_plugins(ctx: Context) -> dict[str, Path]:
    """Return {plugin_name: executable_path} with garden plugins overriding PATH plugins."""
    found: dict[str, Path] = {}
    prefixes = tuple(dict.fromkeys((f"{ctx.prog}-", "locezos-")))

    for raw_dir in os.environ.get("PATH", "").split(os.pathsep):
        if not raw_dir:
            continue
        pdir = Path(raw_dir)
        if not pdir.is_dir():
            continue
        try:
            entries = sorted(pdir.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not _is_executable_file(entry):
                continue
            for pref in prefixes:
                if entry.name.startswith(pref) and len(entry.name) > len(pref):
                    name = entry.name.removeprefix(pref)
                    found.setdefault(name, entry)

    garden_plugins = ctx.garden_root / "plugins"
    if garden_plugins.is_dir():
        for entry in sorted(garden_plugins.iterdir()):
            if _is_executable_file(entry) and not entry.name.startswith("."):
                found[entry.name] = entry

    return dict(sorted(found.items()))


def find_plugin(ctx: Context, name: str) -> Path | None:
    if not name or "/" in name or name.startswith("-"):
        return None
    return discover_plugins(ctx).get(name)


def run_plugin(ctx: Context, host: str, plugin: Path, argv: list[str]) -> int:
    env = os.environ.copy()
    env.update({
        "LOCEZOS_HOST": host,
        "LOCEZOS_ROOT": str(ctx.framework_root),
        "LOCEZOS_GARDEN": str(ctx.garden_root),
        "LOCEZOS_PROG": ctx.prog,
    })
    sys.stdout.flush()
    cp = subprocess.run([str(plugin), *argv], env=env, check=False)
    return cp.returncode
