"""Zero-heavy-import CLI entrypoint, declarative parser compiler, lazy dispatch & plugin runner."""

from __future__ import annotations

import importlib
import os
import sys

from . import completions

_mod = lambda name: importlib.import_module(f".{name}", __package__)

def _argparse():
    import argparse as ap
    globals()["argparse"] = ap
    return ap
def _populate(ap, parser, node: dict, *, host_default: str | None = None, only_sub: str | None = None) -> None:
    if "handler" in node or "defaults" in node:
        parser.set_defaults(**node.get("defaults", {}), **({"handler": node["handler"]} if "handler" in node else {}))
    def _add(tgt, names: tuple[str, ...], raw: dict) -> None:
        kw = {k: (int if k == "type" and v == "int" else (ap.SUPPRESS if k == "default" and v == "_SUPPRESS_" else v)) for k, v in raw.items()}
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
        sp = parser.add_subparsers(dest=node["sub_dest"], required=bool(node.get("sub_req")), parser_class=ap.ArgumentParser)
        chosen = {only_sub: subs[only_sub]} if (only_sub and only_sub in subs) else subs
        for name, child in chosen.items():
            pkw = {"help": ap.SUPPRESS if child.get("hidden") else child.get("help")}
            if "description" in child:
                pkw["description"] = child["description"]
            _populate(ap, sp.add_parser(name, **pkw), child)

def _format_root_help(prog: str, desc: str) -> str:
    subs = completions.CLI_SCHEMA["subs"]
    lines = [
        f"usage: {prog} [-h] [-V] [-H HOST] [-G GARDEN] <command> ...",
        "",
        desc,
        "",
        "Options:",
        "  -h, --help            Show this help message and exit",
        "  -V, --version         Show LocezOS version and exit",
        "  -H, --host HOST       Target host under hosts/",
        "  -G, --garden GARDEN   Host garden repository path",
    ]
    for group_title, cmds in completions.CLI_GROUPS:
        lines.extend(["", f"{group_title}:"])
        for name in cmds:
            if (node := subs.get(name)) and not node.get("hidden"):
                lines.append(f"  {name:<10} {node.get('help', '')}")
    lines.extend(["", f"Run '{prog} <command> --help' for subcommands and options.", ""])
    return "\n".join(lines)

def build_parser(*, prog: str | None = None, brand: str | None = None, only_sub: str | None = None):
    ap = _argparse()
    class _LazyVersionAction(ap.Action):
        def __init__(self, option_strings, dest=ap.SUPPRESS, default=ap.SUPPRESS, brand="LocezOS", help=None):
            super().__init__(option_strings=option_strings, dest=dest, default=default, nargs=0, help=help)
            self._brand = brand
        def __call__(self, parser, namespace, values, option_string=None):
            print(f"✿ {self._brand} {_mod('config').locezos_version()}")
            parser.exit()
    rp = prog or os.path.basename(sys.argv[0]) or "locezos"
    rb = brand or ("LocezOS" if rp == "locezos" else rp)
    desc = "✿ LocezOS — Declarative multi-host Gentoo system manager ✦" if rp == "locezos" else f"✿ {rb} — Declarative Gentoo system manager (powered by LocezOS) ✦"
    class _RootParser(ap.ArgumentParser):
        def format_help(self) -> str:
            return _format_root_help(self.prog, self.description or desc)
    p = _RootParser(prog=rp, description=desc)
    p.add_argument("-V", "--version", action=_LazyVersionAction, brand=rb, help="Show LocezOS version and exit")
    _populate(ap, p, completions.CLI_SCHEMA, host_default=os.uname().nodename, only_sub=only_sub)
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

def parse_cli_args(parser, argv: list[str]):
    norm, (idx, _, _) = list(argv), _scan_globals(argv)
    if idx is not None and norm[idx] == "seed":
        tail = norm[idx + 1 :]
        if tail and tail[0] not in ("host", "garden") and not any(t in ("-h", "--help") for t in tail):
            norm = [*norm[: idx + 1], "garden", *tail]
    elif idx is not None and norm[idx : idx + 2] == ["mix", "use"] and not any(t in ("-h", "--help") for t in norm[idx + 2 :]):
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
def _try_dispatch_plugin(parser, argv: list[str]) -> int | None:
    idx, host, garden = _scan_globals(argv)
    if idx is None:
        return None
    sub = next((a for a in parser._actions if isinstance(a, _argparse()._SubParsersAction)), None) if parser is not None else None
    if argv[idx] in (sub.choices if sub is not None else completions.CLI_SCHEMA["subs"]):
        return None
    ctx, plugs = _load_ctx(garden), _mod("plugins")
    return plugs.run_plugin(ctx, host, p, argv[idx + 1 :]) if (p := plugs.find_plugin(ctx, argv[idx])) is not None else None
def main(argv: list[str] | None = None) -> None:
    raw = sys.argv[1:] if argv is None else argv
    if raw in (["-V"], ["--version"]):
        cfg = _mod("config")
        print(f"✿ {cfg.BRAND} {cfg.locezos_version()}")
        return
    try:
        idx, _, _ = _scan_globals(raw)
        if idx is not None and raw[idx] not in completions.CLI_SCHEMA["subs"]:
            if (rc := _try_dispatch_plugin(None, raw)) is not None:
                sys.exit(rc)
            prog = os.path.basename(sys.argv[0]) or "locezos"
            print(f"{prog}: error: unknown command '{raw[idx]}' (run '{prog} --help' for built-in commands)", file=sys.stderr)
            sys.exit(2)
        args = parse_cli_args(build_parser(only_sub=(raw[idx] if idx is not None else None)), raw)
        import subprocess
        try:
            resolve_handler(args.handler)(_load_ctx(args.garden), args)
        except subprocess.CalledProcessError as exc:
            sys.exit(exc.returncode)
    except (OSError, ValueError, RuntimeError) as exc:
        _mod("ui").die(str(exc))
def __getattr__(name: str):
    if name == "argparse":
        return _argparse()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
