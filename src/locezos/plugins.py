"""Git/kubectl-style external subcommand plugin discovery and execution."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from .context import Context

def _is_exec(p: str | Path) -> bool:
    return os.path.isfile(p) and os.access(p, os.X_OK)
def _prefixes(prog: str) -> tuple[str, ...]:
    return (f"{prog}-",) if prog == "locezos" else (f"{prog}-", "locezos-")
def find_plugin(ctx: Context, name: str) -> Path | None:
    if not name or "/" in name or name.startswith(("-", ".")):
        return None
    if _is_exec(gp := ctx.garden_root / "plugins" / name):
        return gp
    for d in filter(None, os.environ.get("PATH", "").split(os.pathsep)):
        for pref in _prefixes(ctx.prog):
            if _is_exec(cand := os.path.join(d, f"{pref}{name}")):
                return Path(cand)
    return None
def run_plugin(ctx: Context, host: str, plugin: Path, argv: list[str]) -> int:
    env = {**os.environ, "LOCEZOS_HOST": host, "LOCEZOS_ROOT": str(ctx.framework_root), "LOCEZOS_GARDEN": str(ctx.garden_root), "LOCEZOS_PROG": ctx.prog}
    sys.stdout.flush()
    return subprocess.run([str(plugin), *argv], env=env, check=False).returncode
