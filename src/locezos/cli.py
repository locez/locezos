"""Zero-heavy-import CLI entrypoint, declarative parser compiler, lazy dispatch & plugin runner."""

from __future__ import annotations

import argparse
import importlib
import os
import sys

from . import completions

_COMPAT = {"cmd_card": "layers", "cmd_diff": "layers", "cmd_status": "layers", "cmd_bloom": "layers", "cmd_update": "fleet"}
_mod = lambda name: importlib.import_module(f".{name}", __package__)

class _LazyVersionAction(argparse.Action):
    def __init__(self, option_strings, dest=argparse.SUPPRESS, default=argparse.SUPPRESS, brand="LocezOS", help=None):
        super().__init__(option_strings=option_strings, dest=dest, default=default, nargs=0, help=help)
        self._brand = brand
    def __call__(self, parser, namespace, values, option_string=None):
        print(f"✿ {self._brand} {_mod('config').locezos_version()}")
        parser.exit()

def _populate(parser: argparse.ArgumentParser, node: dict, *, host_default: str | None = None) -> None:
    if "handler" in node or "defaults" in node:
        parser.set_defaults(**node.get("defaults", {}), **({"handler": node["handler"]} if "handler" in node else {}))
    def _add(tgt, names: tuple[str, ...], raw: dict) -> None:
        kw = {k: (int if k == "type" and v == "int" else (argparse.SUPPRESS if k == "default" and v == "_SUPPRESS_" else v)) for k, v in raw.items()}
        if host_default is not None and names == ("-H", "--host") and kw.get("default") is None:
            kw["default"] = host_default
        tgt.add_argument(*names, **kw)
    for names, kw in node.get("args", ()):
        _add(parser, names, kw)
    for grp_args in node.get("mutex", ()):
        grp = parser.add_mutually_exclusive_group()
        for names, kw in grp_args:
            _add(grp, names, kw)
    if subs := node.get("subs"):
        sp = parser.add_subparsers(dest=node["sub_dest"], required=bool(node.get("sub_req")))
        for name, child in subs.items():
            _populate(sp.add_parser(name, help=child.get("help")), child)

def build_parser(*, prog: str | None = None, brand: str | None = None) -> argparse.ArgumentParser:
    rp = prog or os.path.basename(sys.argv[0]) or "locezos"
    rb = brand or ("LocezOS" if rp == "locezos" else rp)
    desc = "✿ LocezOS — Declarative multi-host Gentoo system manager ✦" if rp == "locezos" else f"✿ {rb} — Declarative Gentoo system manager (powered by LocezOS) ✦"
    p = argparse.ArgumentParser(prog=rp, description=desc)
    p.add_argument("-V", "--version", action=_LazyVersionAction, brand=rb, help="Show LocezOS version and exit")
    _populate(p, completions.CLI_SCHEMA, host_default=os.uname().nodename)
    return p

def _scan_globals(argv: list[str]) -> tuple[int | None, str, str | None]:
    h, g, i = os.uname().nodename, None, 0
    while i < len(argv):
        t = argv[i]
        if t in ("-H", "--host", "-G", "--garden") and i + 1 < len(argv):
            h, g, i = (argv[i + 1] if t in ("-H", "--host") else h), (argv[i + 1] if t in ("-G", "--garden") else g), i + 2
        elif t.startswith(("--host=", "--garden=")) or (len(t) > 2 and t[:2] in ("-H", "-G")):
            is_h, val = t.startswith(("-H", "--host=")), (t.split("=", 1)[1] if "=" in t else t[2:])
            h, g, i = (val if is_h else h), (val if not is_h else g), i + 1
        else:
            return (None if t.startswith("-") else i), h, g
    return None, h, g

def parse_cli_args(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    norm, (idx, _, _) = list(argv), _scan_globals(argv)
    if idx is not None and norm[idx : idx + 2] == ["mix", "use"] and not any(t in ("-h", "--help") for t in norm[idx + 2 :]):
        opts, pos, sep = [], [], False
        for tok in norm[idx + 2 :]:
            if not sep and tok == "--":
                sep = True
            elif not sep and tok in completions.MIX_USE_OPTS:
                opts.append(tok)
            elif not sep and len(tok) > 2 and tok[0] == "-" and not tok.startswith("--") and set(tok[1:]) <= {"a", "y"}:
                opts.extend(f"-{c}" for c in tok[1:])
            else:
                pos.append(tok)
        norm = [*norm[: idx + 2], *opts, "--", *pos]
    return parser.parse_args(norm)

def resolve_handler(handler_spec: str):
    mod, fn = handler_spec.split(":", 1)
    return globals()[fn] if mod == "cli" else getattr(_mod(mod), fn)

def _load_ctx(garden: str | None):
    ctx = _mod("context").Context.from_cli(garden)
    if garden and not ctx.garden_root.is_dir():
        _mod("ui").die(f"garden directory not found: {ctx.garden_root}")
    return ctx

def _try_dispatch_plugin(parser: argparse.ArgumentParser, argv: list[str]) -> int | None:
    sub = next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)
    idx, host, garden = _scan_globals(argv)
    if idx is None or (sub is not None and argv[idx] in sub.choices):
        return None
    ctx, plugs = _load_ctx(garden), _mod("plugins")
    return plugs.run_plugin(ctx, host, p, argv[idx + 1 :]) if (p := plugs.find_plugin(ctx, argv[idx])) is not None else None

def main(argv: list[str] | None = None) -> None:
    raw = sys.argv[1:] if argv is None else argv
    if raw in (["-V"], ["--version"]):
        cfg = _mod("config")
        print(f"✿ {cfg.BRAND} {cfg.locezos_version()}")
        return
    parser = build_parser()
    if (rc := _try_dispatch_plugin(parser, raw)) is not None:
        sys.exit(rc)
    args = parse_cli_args(parser, raw)
    import subprocess
    try:
        resolve_handler(args.handler)(_load_ctx(args.garden), args)
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)

def __getattr__(name: str):
    if mod := _COMPAT.get(name):
        return getattr(_mod(mod), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
