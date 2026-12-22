"""Pure-data CLI schema, ultra-fast zero-heavy-import `__complete` engine & shell script renderer."""

from __future__ import annotations

import os
import re
import sys

FILE_DIRECTIVE = "__file__"
_PKG_DIR = os.path.dirname(os.path.realpath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(_PKG_DIR))
_CMD_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_RING_FILE_RE = re.compile(r"^ring-(\d+)\.json\Z")
_PVR_RE, _SUF_RE = re.compile(r"^(\d+(?:\.\d+)*)([a-z]?)(.*)"), re.compile(r"_(alpha|beta|pre|rc|p)(\d*)")
_RANK = {"alpha": -4, "beta": -3, "pre": -2, "rc": -1, "p": 1}
_FLAG_RE, _TAG_RE = re.compile(r'<flag\s+name=["\']([^"\']+)["\'][^>]*>(.*?)</flag>', re.S), re.compile(r"<[^>]+>")
_HOST_TBL_RE = re.compile(r"^\s*(?:\[host(?:\s*\]|\.)|host\s*[=.])", re.M)
MIX_USE_OPTS = frozenset({"--rm", "-a", "--apply", "-y", "--yes"})

_o = lambda ns, h="", **kw: ((ns,) if isinstance(ns, str) else ns, {**({"help": h} if h else {}), **kw})
_f = lambda ns, h="", **kw: _o(ns, h, action="store_true", **kw)
_c = lambda h, handler=None, args=(), **kw: {"help": h, **({"handler": handler} if handler else {}), **({"args": list(args)} if args else {}), **kw}

_DRY, _JSON, _YES = _f(("-n", "--dry-run"), "Preview changes"), _f("--json", "Output JSON"), _f(("-y", "--yes"), "Non-interactive")
_DRY_S, _JSON_S, _STRICT_S, _FILE_S = _f(("-n", "--dry-run"), "Preview changes", default="_SUPPRESS_"), _f("--json", "Output JSON", default="_SUPPRESS_"), _f("--strict", "Warnings fail", default="_SUPPRESS_"), _o("--file", "Lockfile path", default="_SUPPRESS_")
_APPLY, _WOV = _f(("-a", "--apply"), "Bloom & apply"), _f("--with-overlays", "Auto-declare overlays")
_GH = _o("--hosts", "Comma-separated fleet hosts", default="_SUPPRESS_")
_PROV = (_o("--preset", "Host preset", default="server"), _o("--mixins", "Comma-separated mixins"), _f("--no-binpkg", "Compile from source"), _o("--binhost", choices=("official", "ustc", "tuna"), default="official"), _o("--ssh-port", type="int", default=22))

CLI_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Create & Compose", ("seed", "wish", "mix")),
    ("Apply & Maintain", ("bloom", "weave", "prune", "gather")),
    ("Inspect & Diagnose", ("card", "status", "doctor")),
    ("History, Secrets & Fleet", ("rings", "veil", "garden")),
)

CLI_SCHEMA: dict = {
    "args": [_o(("-H", "--host"), "Target host under hosts/", default=None), _o(("-G", "--garden"), "Host garden repository path")],
    "sub_dest": "command", "sub_req": True,
    "subs": {
        "seed": _c(
            "✦ Seed a garden repo or scaffold a new host (`seed host`)",
            "init_host:cmd_seed",
            [_o("--name", "Garden repo name", default="_SUPPRESS_"), _f("--no-link", "Do not link as default garden", default="_SUPPRESS_"), _f("--force", "Overwrite existing scaffold files", default="_SUPPRESS_")],
            description="Seed a personal garden repository ('locezos seed [dir]') or scaffold a new host ('locezos seed host [name]').",
            defaults={"seed_action": "garden", "path": None, "name": None, "no_link": False, "force": False},
            sub_dest="seed_action",
            subs={
                "garden": _c(
                    "Seed a standalone personal garden repo (default)",
                    "init_host:cmd_seed",
                    args=[_o("path", "Garden directory (default: ~/locezos-blooms)", nargs="?", default=None), _o("--name", "Garden repo name", default="_SUPPRESS_"), _f("--no-link", "Do not link as default garden", default="_SUPPRESS_"), _f("--force", "Overwrite existing scaffold files", default="_SUPPRESS_")],
                ),
                "host": _c(
                    "Scaffold or cast a new host (unified host.toml or --classic)",
                    "wish:cmd_seed_host",
                    args=[
                        _o("wish_host", "Target host name", nargs="?", metavar="name", default=None),
                        _o(("-H", "--host"), "Target host name", dest="init_host", default=None),
                        _o("--preset", "Host preset", default=None),
                        _o("--mixins", "Comma-separated mixins", default=None),
                        _o("--from", "Clone mixins & config from an existing host", dest="from_host", default=None),
                        _o("--arch", "Target architecture", choices=("auto", "amd64", "arm64"), default="auto"),
                        _o(("--binhost", "--mirror"), "Binary host mirror", dest="binhost", choices=("official", "ustc", "tuna"), default="official"),
                        _f("--no-binpkg", "Compile from source"),
                        _WOV,
                        _o("--ssh-port", "SSH daemon port", type="int", default=None),
                        _o("--timezone", "IANA timezone", default=None),
                        _o("--locale", "System locale", default=None),
                        _o("--keymap", "Console keymap", default=None),
                        _o("--username", "Primary user account", default=None),
                        _o("--shell", "Primary user login shell", default=None),
                        _o("--sudo", "Primary user sudo mode", choices=("wheel", "nopasswd", "none"), default=None),
                        _o("--ssh-key", "SSH public key or github:<handle>", default=None),
                        _f("--non-interactive", "Skip TUI wizard and scaffold directly"),
                        _f("--force", "Overwrite existing host config"),
                    ],
                    mutex=[
                        [_f("--v3", "Enable x86-64-v3"), _f("--no-v3", "Disable x86-64-v3")],
                        [_f("--probe", "Probe local hardware"), _f("--portable", "Use offline portable defaults")],
                        [_f("--unified", "Generate single-file hosts/<host>/host.toml (default)"), _f("--classic", "Generate classic multi-file profiles/hosts/<host>/ layout")],
                    ],
                ),
            },
        ),
        "wish": _c("✿ Poetic interactive setup wizard for new hosts", "wish:cmd_wish", [
            _o("wish_host", "Target host name", nargs="?", metavar="host", default=None),
            _o(("-H", "--host"), "Target host name", dest="host", default="_SUPPRESS_"),
            _o("--preset", "Host preset", default=None),
            _o("--arch", "Target architecture", choices=("auto", "amd64", "arm64"), default="auto"),
            _f("--portable", "Use offline portable defaults"),
            _o(("--binhost", "--mirror"), "Binary host mirror", choices=("official", "ustc", "tuna"), default="official"),
            _WOV,
            _o("--timezone", "IANA timezone", default=None),
            _o("--locale", "System locale", default=None),
            _o("--keymap", "Console keymap", default=None),
            _o("--username", "Primary user account", default=None),
            _o("--shell", "Primary user login shell", default=None),
            _o("--sudo", "Primary user sudo mode", choices=("wheel", "nopasswd", "none"), default=None),
            _o("--ssh-key", "SSH public key or github:<handle>", default=None),
            _o("--ssh-port", "SSH daemon port", type="int", default=None),
            _f("--classic", "Generate classic multi-file profiles/hosts/<host>/ layout instead of single-file host.toml", default=False),
            _f("--non-interactive", "Skip TUI and cast directly"),
            _f("--force", "Overwrite existing host config"),
        ]),
        "mix": _c("✿ Compose mixins, packages, USE, services, network & overlays", "mix:cmd_mix", defaults={"mix_action": "show"}, sub_dest="mix_action", subs={
            "show": _c("Show host composition (default)"),
            "list": _c("List available mixins & presets", "mixins:cmd_mixins", args=[_o("--arch", "Filter by arch", choices=("amd64", "arm64")), _o("--tier", "Filter by tier", choices=("core", "desktop", "extra", "garden")), _f("--pure", "Pure ::gentoo mixins only")]),
            "add": _c("Add mixin(s)/package(s)", args=[_o("targets", nargs="+"), _WOV, _APPLY, _YES]),
            "rm": _c("Remove/exclude mixin(s)/package(s)", args=[_o("targets", nargs="+"), _APPLY]),
            "pick": _c("Cherry-pick package(s) from a mixin", args=[_o("mixin"), _o("packages", nargs="+"), _WOV, _APPLY, _YES]),
            "use": _c("Set/remove per-package USE flags", args=[_o("atom"), _o("flags", nargs="*"), _f("--rm"), _APPLY, _YES]),
            "service": _c("Manage systemd service overrides", args=[_o("svc_action", choices=("enable", "disable", "rm")), _o("units", nargs="+"), _f("--user"), _APPLY]),
            "adopt": _c("Adopt ad-hoc @world packages", args=[_o("packages", nargs="*"), _f("--all"), _APPLY]),
            "inspect": _c("Inspect a mixin", args=[_o("mixin")]),
            "ui": _c("Interactive Mix Studio TUI", args=[_o("section", nargs="?"), _WOV, _APPLY, _YES]),
            "search": _c("Fast Portage package search", args=[_o("query"), _f("--pick"), _APPLY, _YES]),
            "overlay": _c("Manage custom overlays", sub_dest="overlay_action", sub_req=True, subs={
                "add": _c("Declare an overlay", args=[_o("name"), _o("uri", nargs="?"), _o("--sync-type", default="git"), _f("--all-keywords"), _APPLY]),
                "rm": _c("Remove a host overlay", args=[_o("name"), _APPLY]),
            }),
        }),
        "bloom": _c("✦ Reconcile declared layers & record an immutable Ring", "packages:cmd_bloom", [
            _o("target", "Layer to reconcile (default: all)", nargs="?", choices=("all", "portage", "etc", "services", "eselect", "kernel", "realm", "veil"), default="all"),
            _DRY,
            _f("--diff", "Show inline diffs during --dry-run", default=False),
            _f("--no-ring", "Skip recording an immutable Ring", default=False),
            _o("--note", "Annotate the recorded Ring", default=None),
            _f("--weave", "Also weave @profile packages after blooming", default=False),
            _YES,
        ]),
        "weave": _c("✦ Sync Portage & weave @profile, @world, or crossdev", "packages:cmd_weave", [
            _o("scope", "Weave target (default: profile)", nargs="?", choices=("profile", "world", "crossdev"), default="profile"),
            _f(("-s", "--sync"), "Sync repos first"),
            _f("--bloom", "Run bloom before weaving"),
            _YES,
            _DRY,
        ]),
        "prune": _c("✦ Deselect redundant world entries & depclean", "packages:cmd_prune", [_DRY]),
        "gather": _c("✦ Gather autounmask fragments & kernel .config", "packages:cmd_gather", [_o("scope", "Scope to gather (default: all)", nargs="?", choices=("all", "portage", "kernel"), default="all"), _f("--running", "Read /proc/config.gz")]),
        "card": _c("✿ Display host card, badges, lock & active mixins", "layers:cmd_card", [_JSON]),
        "status": _c("✧ Inspect drift, hardware (`probe`), or AI context (`context`)", "layers:cmd_status", [_JSON_S], defaults={"status_action": "drift", "json": False}, sub_dest="status_action", subs={
            "drift": _c("Inspect layer & @world drift (default)", "layers:cmd_status", args=[_JSON_S]),
            "probe": _c("Inspect local hardware & build budget", "hardware:cmd_probe", args=[_JSON_S]),
            "context": _c("Emit host & garden context snapshot", "ai:cmd_context", args=[_JSON_S, _f("--no-doctor", "Skip doctor checks"), _f("--no-probe", "Skip hardware probe")]),
        }),
        "doctor": _c("✦ Run health checks, strict lint (`lint`), or pre-apply gate (`verify`)", "doctor:cmd_doctor", [_JSON_S, _STRICT_S], defaults={"doctor_action": "check", "json": False, "strict": False}, sub_dest="doctor_action", subs={
            "check": _c("Run Gentoo & LocezOS health checks (default)", "doctor:cmd_doctor", args=[_JSON_S, _STRICT_S]),
            "lint": _c("Validate Portage profiles, manifests & privacy", "mixins:cmd_lint", args=[_STRICT_S]),
            "verify": _c("Pre-approval gate: lint + bloom dry-run + git", "ai:cmd_verify", args=[_f("--weave", "Run emerge -pv @profile"), _f("--no-strict", "Allow lint warnings"), _JSON_S]),
        }),
        "rings": _c("✿ Inspect, diff, rollback & prune immutable Ring generations", "chrono:cmd_rings", [_JSON_S], defaults={"rings_action": "list", "json": False}, sub_dest="rings_action", subs={
            "list": _c("List recorded Rings (default)", args=[_JSON_S]),
            "diff": _c("Diff two Rings", args=[_o("a", "First ring ID", nargs="?", type="int", default=None), _o("b", "Second ring ID", nargs="?", type="int", default=None), _JSON_S]),
            "rollback": _c("Atomically roll back managed /etc to an earlier Ring", args=[_o("target_id", "Target ring ID (default: previous)", nargs="?", type="int", default=None), _DRY, _YES, _JSON_S]),
            "prune": _c("Prune old Rings & unreferenced blobs", args=[_o("--keep", "Rings to retain", type="int", default=10), _DRY, _JSON_S]),
        }),
        "veil": _c("✦ Manage age-encrypted host secrets", "veil:cmd_veil", [_JSON_S], defaults={"veil_action": "status", "json": False}, sub_dest="veil_action", subs={
            "init": _c("Initialize host Veil recipient & key", args=[_o("--ssh", "Existing SSH public key path", default=None), _o("--key", "Identity key path", default=None), _f("--force", "Overwrite existing recipient/key")]),
            "seal": _c("Encrypt a secret into hosts/<host>/secrets/", args=[_o("name", "Secret name"), _o("src_file", "Plaintext file (default: stdin)", nargs="?", default=None), _o("--recipient", "Explicit age/SSH recipient", default=None)]),
            "reveal": _c("Decrypt secrets to /run/secrets (0400)", args=[_o("name", "Single secret name", nargs="?", default=None), _o("--out-dir", "Output directory", default=None), _o("--key", "Identity key path", default=None), _DRY]),
            "status": _c("Show Veil recipients & secret status", args=[_o("--out-dir", "Output directory", default=None), _o("--key", "Identity key path", default=None), _JSON_S]),
        }),
        "garden": _c(
            "✿ Manage fleet, updates, deploy, lockfile, export & host migration",
            "fleet:cmd_garden",
            [_GH, _JSON_S, _STRICT_S, _DRY_S],
            defaults={"garden_action": "status", "hosts": None, "json": False, "strict": False, "dry_run": False, "no_link": False, "no_bloom": False},
            sub_dest="garden_action",
            subs={
                "status": _c("Parallel fleet status (default)", args=[_GH, _JSON_S]),
                "doctor": _c("Parallel fleet health checks", args=[_GH, _JSON_S, _STRICT_S]),
                "bloom": _c("Bloom across fleet", args=[_GH, _DRY_S]),
                "update": _c("Git-pull repos & bloom (local or fleet)", args=[_GH, _f("--no-bloom", "Skip blooming after git pull"), _f("--local", "Update local machine only"), _DRY_S]),
                "clone": _c("Clone a shared garden repo and link it", args=[_o("url", "Git repository URL"), _o("dest", "Destination directory", nargs="?", default=None), _f("--no-link", "Do not link as default garden")]),
                "link": _c("Bind a garden directory as default", args=[_o("path", "Garden directory (default: cwd)", nargs="?", default=None)]),
                "deploy": _c("Deploy to a remote host over SSH", "deploy:cmd_deploy", args=[_o("target", "SSH target or garden.toml host alias"), _o(("-H", "--host"), "Target host name", dest="name_host"), _o("--name", "Remote CLI alias", dest="alias"), *_PROV, _o("--ssh-key", "SSH public key or path"), _f("--reinstall", "Wipe & reinstall Gentoo"), _o("--repo-url", "Upstream locezos git URL"), _o("--garden-url", "Personal garden git URL"), _f("--skip-weave", "Skip remote weave"), _f("--no-pull-back", "Do not pull scaffolded host back"), _YES, _DRY_S]),
                "lock": _c("Lock, verify & sync locezos.lock", "amber:cmd_amber", [_FILE_S, _JSON_S, _STRICT_S, _DRY_S, _f("--force", "Allow dirty tree checkout", default="_SUPPRESS_")], defaults={"amber_action": "lock", "file": None, "force": False}, sub_dest="amber_action", subs={
                    "lock": _c("Freeze garden state to locezos.lock (default)", args=[_FILE_S, _JSON_S]),
                    "check": _c("Verify garden against locezos.lock", args=[_STRICT_S, _FILE_S, _JSON_S]),
                    "sync": _c("Checkout locked git revisions", args=[_DRY_S, _f("--force", "Allow dirty tree checkout", default="_SUPPRESS_"), _FILE_S, _JSON_S]),
                }),
                "export": _c("Export a sanitized shareable host recipe bundle", "amber:cmd_export", args=[_o("dest", "Export path (dir or .tar.gz)"), _f("--no-lock", "Omit locezos.lock from export"), _f("--single-file", "Export a single distilled host.toml alongside referenced assets", default=False), _JSON_S]),
                "migrate": _c("Migrate classic multi-file host into single-file host.toml", "grimoire:cmd_distill", args=[_DRY_S, _f("--show-compiled", "Preview compiled Portage files"), _f("--prune-legacy", "Remove superseded legacy host files"), _o("--out", "Output path (default: hosts/<host>/host.toml)", default=None), _JSON_S]),
            },
        ),
        "completions": _c("✦ Generate Fish/Zsh/Bash completions", "completions:cmd_completions", [_o("shell", nargs="?", choices=("fish", "zsh", "bash"), default="fish"), _o("--name"), _f("--write")], hidden=True),
    },
}

def _die(msg: str) -> None:
    print(f"✖ Error: {msg}", file=sys.stderr)
    raise SystemExit(1)
def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""
def _scan(path: str, *, dirs: bool = True, exts: tuple[str, ...] | None = None, skip_dot: bool = False) -> list[str]:
    try:
        with os.scandir(path) as it:
            return sorted(e.name for e in it if (not skip_dot or not e.name.startswith(".")) and (e.is_dir() if dirs else e.is_file()) and (exts is None or e.name.endswith(exts)))
    except OSError:
        return []
def _resolve_garden(explicit: str | None, fw: str) -> str:
    if explicit or (explicit := os.environ.get("LOCEZOS_GARDEN", "").strip()):
        return os.path.realpath(os.path.expanduser(explicit))
    cur = os.path.realpath(os.getcwd())
    while cur != os.path.dirname(cur):
        if cur != fw and os.path.isdir(os.path.join(cur, "hosts")) and os.path.isfile(os.path.join(cur, "profiles", "repo_name")):
            return cur
        cur = os.path.dirname(cur)
    for cfg in (os.path.expanduser("~/.config/locezos/garden"), "/etc/locezos/garden"):
        if (ls := _lines(cfg)) and os.path.isdir(cand := os.path.realpath(os.path.expanduser(ls[0]))):
            return cand
    return fw

_lines = lambda p: [s for raw in _read(p).splitlines() if (s := raw.strip()) and not s.startswith("#")]
_grepo = lambda g: ls[0] if (ls := _lines(os.path.join(g, "profiles", "repo_name"))) else "locezos"
def _read_unified(g: str, h: str) -> dict | None:
    if not (txt := _read(os.path.join(g, "hosts", h, "host.toml"))) or not _HOST_TBL_RE.search(txt):
        return None
    import tomllib
    try:
        d = tomllib.loads(txt)
        return d if isinstance(d.get("host"), dict) else None
    except ValueError:
        return None
def _hosts(g: str) -> list[str]:
    found = {h for h in _scan(os.path.join(g, "profiles", "hosts")) if h != "common"}
    for h in _scan(os.path.join(g, "hosts")):
        if h != "common" and (h in found or _read_unified(g, h) is not None):
            found.add(h)
    return sorted(found)
_mixins = lambda fw, g: sorted(set(_scan(os.path.join(fw, "profiles", "mixins"))) | (set(_scan(os.path.join(g, "profiles", "mixins"))) if g != fw else set()))
def _active(g: str, h: str) -> list[str]:
    if (u := _read_unified(g, h)) is not None:
        return [str(m) for m in u["host"].get("mixins", ()) if isinstance(m, str)]
    return [ln.split("mixins/", 1)[1] for ln in _lines(os.path.join(g, "profiles", "hosts", h, "parent")) if "mixins/" in ln]
_secrets = lambda g, h: [f[:-4] for f in _scan(os.path.join(g, "hosts", h, "secrets"), dirs=False, exts=(".age",))]
def _rings() -> list[str]:
    rdir = os.path.expanduser(os.environ.get("LOCEZOS_RINGS_DIR", "").strip() or "/var/lib/locezos/rings")
    ids = {int(m.group(1)) for fn in _scan(rdir, dirs=False, exts=(".json",)) if (m := _RING_FILE_RE.match(fn)) and int(m.group(1)) >= 1}
    return [str(i) for i in sorted(ids, reverse=True)]
_cdir = lambda: os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "locezos")
_nargs = lambda n: [*n.get("args", ()), *(a for g in n.get("mutex", ()) for a in g)]
_vopts = lambda n: {s: kw for ns, kw in _nargs(n) if ns[0].startswith("-") and kw.get("action") != "store_true" for s in ns}

def _mixin_pkgs(fw: str, g: str, name: str) -> list[str]:
    mroots = {r: os.path.realpath(os.path.join(r, "profiles", "mixins")) for r in (fw, g)}
    start = next((p for r in ((g, fw) if g != fw else (fw,)) if os.path.isdir(p := os.path.join(mroots[r], name))), "")
    if not start:
        return []
    up, gp, sreal = "locezos:mixins/", (f"{_grepo(g)}:mixins/" if g != fw else None), os.path.realpath(start)
    order, visited = [], {sreal}
    def _parents(cur: str) -> list[str]:
        repo = fw if cur.startswith(mroots[fw] + os.sep) else g
        out = []
        for ln in _lines(os.path.join(cur, "parent")):
            tr, raw = (fw, os.path.join(mroots[fw], ln[len(up):])) if ln.startswith(up) else ((g, os.path.join(mroots[g], ln[len(gp):])) if (gp and ln.startswith(gp)) else ((repo, os.path.join(mroots[repo], ln[13:])) if ln.startswith("../../mixins/") else ((repo, os.path.join(cur, ln)) if (ln.startswith("../") and not ln.startswith("../../")) else ("", ""))))
            if tr and os.path.isdir(tgt := os.path.realpath(raw)) and tgt.startswith(mroots[tr] + os.sep):
                out.append(tgt)
        return out
    def _walk(cur: str) -> None:
        if cur in visited:
            return
        visited.add(cur)
        for tgt in _parents(cur):
            _walk(tgt)
        order.append(cur)
    for tgt in _parents(sreal):
        if tgt in visited:
            if tgt in order:
                order.remove(tgt)
                order.append(tgt)
        else:
            _walk(tgt)
    pkgs: list[str] = []
    for d in (*order, sreal):
        for ln in _lines(os.path.join(d, "packages")):
            pkgs = [p for p in pkgs if p != ln[1:]] if ln.startswith("-") else ([*pkgs, ln] if ln not in pkgs else pkgs)
    return pkgs

def _overlays() -> list[str]:
    xp = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "eselect-repo", "repositories.xml")
    try:
        st = os.stat(xp)
        hdr, cf = f"# {st.st_mtime_ns}:{st.st_size}", os.path.join(_cdir(), "overlay-names.tsv")
        if (cached := _read(cf)).startswith(hdr + "\n"):
            return [ln for ln in cached.splitlines()[1:] if ln.strip()]
        names = sorted(set(re.findall(r"<name>([^<]+)</name>", _read(xp))))
        os.makedirs(os.path.dirname(cf), exist_ok=True)
        with open(tmp := f"{cf}.tmp.{os.getpid()}", "w", encoding="utf-8") as fh:
            fh.write(hdr + "\n" + "\n".join(names) + ("\n" if names else ""))
        os.replace(tmp, cf)
        return names
    except OSError:
        return []

def _portage():
    import importlib
    return importlib.import_module(".portage", __package__)
def _pkg_prefix(query: str, *, cat: str | None = None, limit: int = 80) -> list[tuple[str, str]]:
    try:
        st = os.stat("/var/cache/eix/portage.eix")
        hdr, key = f"# {st.st_mtime_ns}:{st.st_size}\n".encode(), (f"{cat}/{query}" if cat else query).encode("utf-8")
        path = os.path.join(_cdir(), "pkg-by-cat.tsv" if cat else "pkg-by-name.tsv")
        import mmap
        with open(path, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            if mm[: (hl := len(hdr))] == hdr:
                lo, hi, sz = hl, len(mm), len(mm)
                while lo < hi:
                    mid = (lo + hi) // 2
                    pos = sz if (nl := mm.find(b"\n", mid)) < 0 else nl + 1
                    end = mm.find(b"\n", pos) if pos < sz else -1
                    lo, hi = (pos, hi) if (pos < sz and mm[pos : sz if end < 0 else end] < key) else (lo, mid)
                pos, out = (hl if (p := mm.rfind(b"\n", hl, lo)) < 0 else p + 1), []
                while pos < sz:
                    end = mm.find(b"\n", pos)
                    line, pos = mm[pos : sz if end < 0 else end], (sz if end < 0 else end + 1)
                    if line >= key:
                        if not line.startswith(key):
                            break
                        p = line.decode("utf-8", "replace").split("\t", 1 if cat else 2)
                        out.append((p[-2], p[-1]))
                        if limit and len(out) >= limit:
                            break
                return out
    except (OSError, ValueError):
        pass
    return _portage().pkg_index_search(query, cat=cat, prefix=True, limit=limit)

def _use_flags(atom: str) -> list[tuple[str, bool, str]]:
    if (pm := sys.modules.get("locezos.portage")) is not None:
        return pm.query_package_use_flags(atom)
    base, _, wr = atom.partition("::")
    if "/" not in base or any(c in base for c in "<>=~:*"):
        return []
    rc, repos, sec = "/etc/portage/repos.conf", {}, None
    for f in ([rc] if os.path.isfile(rc) else [os.path.join(rc, n) for n in _scan(rc, dirs=False, exts=(".conf",))]):
        for s in _lines(f):
            if s.startswith("[") and s.endswith("]"):
                sec = s[1:-1].strip()
            elif sec and "=" in s and not s.startswith(";") and (kv := s.split("=", 1))[0].strip() == "location" and kv[1].strip():
                repos[sec] = kv[1].strip()
    if not repos:
        return _portage().query_package_use_flags(atom)
    cat, pkg, gloc = *base.split("/", 1), repos.get("gentoo")
    order = [(wr, repos[wr])] if wr in repos else ([("gentoo", gloc)] if gloc else []) + [(r, p) for r, p in repos.items() if r != "gentoo"]
    arch, bv, ba, pfx, ok = {"x86_64": "amd64", "aarch64": "arm64"}.get(os.uname().machine, "amd64"), None, None, f"{pkg}-", True
    for _, rloc in order:
        for fn in [n for n in _scan(os.path.join(rloc, cat, pkg), dirs=False, exts=(".ebuild",)) if n.startswith(pfx)]:
            if not (txt := _read(os.path.join(rloc, "metadata", "md5-cache", cat, fn[:-7]))):
                ok = False
                break
            kv = dict(ln.split("=", 1) for ln in txt.splitlines() if ln.startswith(("IUSE=", "KEYWORDS=")))
            ver, rev = (rp[0], int(rp[1])) if ("-r" in (v := fn[len(pfx):-7]) and (rp := v.rsplit("-r", 1))[1].isdigit()) else (v, 0)
            m = _PVR_RE.match(ver)
            vk = (tuple(int(x) for x in m.group(1).split(".")), m.group(2), (*((_RANK[k], int(n) if n else 0) for k, n in _SUF_RE.findall(m.group(3))), (0, 0)), rev) if m else ((0,), "", ((0, 0),), rev)
            cand = (vk, kv.get("IUSE", ""), rloc)
            ba = cand if (ba is None or vk > ba[0]) else ba
            bv = cand if (arch in kv.get("KEYWORDS", "").split() and (bv is None or vk > bv[0])) else bv
        if not ok:
            break
    if ok and (ch := bv or ba):
        exp = tuple(f"{n[:-5]}_" for n in _scan(os.path.join(gloc, "profiles", "desc"), dirs=False, exts=(".desc",))) if gloc else ()
        ld = {fm.group(1).strip(): " ".join(_TAG_RE.sub("", fm.group(2)).split()) for fm in _FLAG_RE.finditer(_read(os.path.join(ch[2], base, "metadata.xml")))}
        gd = {k.strip(): v.strip() for ln in _lines(os.path.join(gloc, "profiles", "use.desc")) if " - " in ln for k, v in [ln.split(" - ", 1)]} if gloc else {}
        return sorted((n, t.startswith("+"), ld.get(n) or gd.get(n) or "") for n, t in {t.lstrip("+-"): t for t in ch[1].split() if t.lstrip("+-") and not (exp and t.lstrip("+-").startswith(exp))}.items())
    return _portage().query_package_use_flags(atom)

def _walk_state(prev: list[str]) -> tuple[dict, list[str], list[str], str | None, str | None, str | None, set[str]]:
    node, path, pos, used, hv, gv, pend = CLI_SCHEMA, [], [], set(), None, None, None
    for tok in prev:
        if pend:
            hv, gv, pend = (tok if pend in ("-H", "--host") else hv), (tok if pend in ("-G", "--garden") else gv), None
        elif path == ["mix", "use"] and pos and tok.startswith("-") and tok not in MIX_USE_OPTS and not tok.startswith("--") and not (len(tok) >= 2 and set(tok[1:]) <= {"a", "y"}):
            pos.append(tok)
        elif tok.startswith("-") and tok != "-":
            opt, eq, val = (tok[:2], "=", tok[2:]) if (not tok.startswith("--") and len(tok) > 2 and tok[:2] in ("-H", "-G")) else tok.partition("=")
            used.add(opt)
            hv, gv, pend = (val if eq and opt in ("-H", "--host") else hv), (val if eq and opt in ("-G", "--garden") else gv), (opt if not eq and opt in _vopts(node) else None)
        elif (subs := node.get("subs")) and tok in subs:
            path.append(tok)
            node, pos = subs[tok], []
        else:
            pos.append(tok)
    return node, path, pos, pend, hv, gv, used
def _opt_vals(opt: str, cur: str, node: dict, fw: str, g: str, path: list[str]) -> list[tuple[str, str]]:
    if opt in ("-H", "--host", "--from"):
        return [(h, "Host") for h in _hosts(g) if h.startswith(cur)]
    if opt in ("--hosts", "--mixins"):
        pfx, sep, tail = cur.rpartition(",")
        cands, desc = (_hosts(g), "Fleet host") if opt == "--hosts" else (_mixins(fw, g), "Mixin")
        return [(f"{pfx}{sep}{c}", desc) for c in cands if c not in set(pfx.split(",")) and c.startswith(tail)]
    if opt == "--preset":
        out, sec = {}, None
        for r in (fw, *([g] if g != fw else [])):
            for s in _lines(os.path.join(r, "profiles", "presets.toml")):
                if s.startswith("[") and s.endswith("]"):
                    out.setdefault(sec := s[1:-1].strip(), "Preset")
                elif sec and s.startswith("summary") and "=" in s:
                    out[sec] = s.split("=", 1)[1].strip().strip('"')
        return [(p, d) for p, d in sorted(out.items()) if p.startswith(cur)]
    if opt in ("-G", "--garden", "--ssh", "--key", "--out-dir", "--out", "--file") or (opt == "--ssh-key" and path not in (["wish"], ["seed", "host"])):
        return [(FILE_DIRECTIVE, "")]
    return [(str(c), "") for c in kw["choices"] if str(c).startswith(cur)] if (kw := _vopts(node).get(opt)) and kw.get("choices") else []
def _cats_short(cur: str) -> list[tuple[str, str]]:
    cats = {c for r in _scan("/var/db/repos") for c in _lines(os.path.join("/var/db/repos", r, "profiles", "categories"))}
    return [(f"{c}/", "Category") for c in sorted(cats) if f"{c}/".startswith(cur)] + (_pkg_prefix(cur, limit=80) if len(cur) >= 2 else [])
def _use_cands(pos: list[str], cur: str) -> list[tuple[str, str]]:
    used_b, neg, bp = {f.lstrip("-") for f in pos[1:]}, cur.startswith("-"), cur.lstrip("-")
    return [(f"-{fl}" if neg else fl, f"{d} ({'default:on' if on else 'default:off'})" if d else ("default:on" if on else "default:off")) for fl, on, d in _use_flags(pos[0]) if fl not in used_b and fl.startswith(bp)]

def compute_completions(prev_tokens: list[str], cur: str, *, framework_root=None, garden_root=None) -> list[tuple[str, str]]:
    fw = os.path.realpath(str(framework_root)) if framework_root is not None else _REPO_ROOT
    node, path, pos, pend, hv, gv, used = _walk_state(prev_tokens)
    g, host = (os.path.realpath(str(garden_root)) if garden_root is not None else _resolve_garden(gv, fw)), (hv or os.uname().nodename)
    if pend:
        return _opt_vals(pend, cur, node, fw, g, path)
    if cur.startswith("--") and "=" in cur:
        opt, _, val = cur.partition("=")
        return [(f"{opt}={v}", d) if v != FILE_DIRECTIVE else (v, d) for v, d in _opt_vals(opt, val, node, fw, g, path)]
    if cur.startswith("-"):
        fl = [(o, str(kw.get("help", ""))) for ns, kw in _nargs(node) if ns[0].startswith("-") and not any(s in used for s in ns) for o in ns if o.startswith(cur)]
        return [*_use_cands(pos, cur), *fl] if path == ["mix", "use"] and pos and not cur.startswith("--") else fl
    if (subs := node.get("subs")) and not pos:
        pdir = os.path.join(g, "plugins")
        res = [(k, v.get("help", "")) for k, v in subs.items() if not v.get("hidden") and k.startswith(cur)]
        if path == ["seed"]:
            res.append((FILE_DIRECTIVE, ""))
        if not path:
            res.extend((p, "✦ Garden plugin") for p in _scan(pdir, dirs=False, skip_dot=True) if os.access(os.path.join(pdir, p), os.X_OK) and p.startswith(cur))
        return res
    if (path in (["seed", "garden"], ["garden", "link"], ["garden", "export"]) and not pos) or (path in (["garden", "clone"], ["veil", "seal"]) and len(pos) == 1):
        return [(FILE_DIRECTIVE, "")]
    if (path == ["rings", "rollback"] and not pos) or (path == ["rings", "diff"] and len(pos) < 2):
        return [(r, "Ring") for r in _rings() if r not in set(pos) and r.startswith(cur)]
    if path in (["veil", "reveal"], ["veil", "seal"]) and not pos:
        return [(s, "Veil secret") for s in _secrets(g, host) if s.startswith(cur)]
    if path and path[0] == "mix":
        sub, skip = path[1], {"gentoo", "locezos", _grepo(g)}
        def hp_raw() -> list[str]:
            if (u := _read_unified(g, host)) is not None:
                pt = u.get("portage") if isinstance(u.get("portage"), dict) else {}
                return [*(p.split("::", 1)[0] for p in pt.get("packages", ()) if isinstance(p, str)), *(f"-{e}" for e in pt.get("exclude", ()) if isinstance(e, str))]
            return _lines(os.path.join(g, "profiles", "hosts", host, "packages"))
        if sub == "add":
            if "::" in cur:
                atom, ovp = cur.split("::", 1)
                loc = [r for r in _scan("/var/db/repos") if r not in skip]
                return [(f"{atom}::{r}", "Synced overlay") for r in loc if r.startswith(ovp)] + [(f"{atom}::{o}", "Gentoo overlay") for o in _overlays() if o not in loc and o.startswith(ovp)]
            if "/" in cur:
                cat, pkg = cur.split("/", 1)
                return _pkg_prefix(pkg, cat=cat, limit=0) + [(f"{cat}/{p}::{r}", f"Overlay: {r}") for r in _scan("/var/db/repos") if r not in skip for p in _scan(os.path.join("/var/db/repos", r, cat)) if p.startswith(pkg)]
            return [(m, "Mixin") for m in _mixins(fw, g) if m not in set(_active(g, host)) | set(pos) and m.startswith(cur)] + _cats_short(cur)
        if sub == "rm":
            act, us, rp = _active(g, host), set(pos), hp_raw()
            hp, excl = {ln for ln in rp if not ln.startswith("-")}, {ln[1:] for ln in rp if ln.startswith("-")}
            inh = {p: m for m in reversed(act) for p in _mixin_pkgs(fw, g, m) if p not in us | hp | excl}
            return [(m, "Active mixin") for m in act if m not in us and m.startswith(cur)] + [(p, "Host package") for p in sorted(hp) if p not in us and p.startswith(cur)] + [(p, f"From {m} (exclude)") for p, m in sorted(inh.items()) if p.startswith(cur)]
        if sub in ("pick", "inspect"):
            return [(m, "Mixin") for m in _mixins(fw, g) if m.startswith(cur)] if not pos else ([(p, f"Package in {pos[0]}") for p in _mixin_pkgs(fw, g, pos[0]) if p not in set(pos[1:]) and p.startswith(cur)] if sub == "pick" else [])
        if sub == "ui" and not pos:
            return [(v, d) for v, d in (("find", "Search & add"), ("packages", "Host overrides"), ("use", "package.use"), ("services", "Systemd units"), ("network", "Firewall & SSH"), ("overlays", "Overlays")) if v.startswith(cur)] + [(m, "Customize mixin") for m in _mixins(fw, g) if m.startswith(cur)]
        if sub == "use":
            if pos:
                return _use_cands(pos, cur)
            if "/" in cur:
                cat, pkg = cur.split("/", 1)
                return _pkg_prefix(pkg, cat=cat, limit=0)
            return _cats_short(cur)
        if sub == "service":
            dirs = ("/usr/lib/systemd/user", "/etc/systemd/user") if "--user" in used else ("/usr/lib/systemd/system", "/etc/systemd/system")
            return [(v, d) for v, d in (("enable", "Enable unit"), ("disable", "Disable unit"), ("rm", "Remove override")) if v.startswith(cur)] if not pos else [(u, "Systemd unit") for u in sorted({u for d in dirs for u in _scan(d, dirs=False, exts=(".service", ".socket", ".timer", ".target"))}) if u not in set(pos[1:]) and u.startswith(cur)]
        if sub == "adopt":
            known = {p for m in _active(g, host) for p in _mixin_pkgs(fw, g, m)} | {ln for ln in hp_raw() if not ln.startswith("-")}
            return [(a, "Ad-hoc @world") for a in sorted(set(_lines("/var/lib/portage/world")) - known) if not a.startswith("cross-") and a not in set(pos) and a.startswith(cur)]
        if sub == "overlay" and not pos:
            if path[2] == "add":
                return [(ov, "Gentoo overlay") for ov in _overlays() if ov.startswith(cur)]
            ovs = {f[:-5] for f in _scan(os.path.join(g, "hosts", host, "repos.conf"), dirs=False, exts=(".conf",))}
            if (u := _read_unified(g, host)) is not None and isinstance(pt := u.get("portage"), dict) and isinstance(uo := pt.get("overlays"), dict):
                ovs.update(k for k in uo if isinstance(k, str))
            return [(o, "Host overlay") for o in sorted(ovs) if o not in skip and o.startswith(cur)]
    pargs = [kw for ns, kw in _nargs(node) if not ns[0].startswith("-")]
    return [(str(c), "") for c in pargs[len(pos)]["choices"] if str(c).startswith(cur)] if len(pos) < len(pargs) and pargs[len(pos)].get("choices") else []

def format_completions(shell: str, items: list[tuple[str, str]]) -> str:
    ls = [v if (v == FILE_DIRECTIVE or shell == "bash" or not d) else f"{v}\t{d.replace(chr(9), ' ').replace(chr(10), ' ')}" for v, d in items]
    return ("\n".join(ls) + "\n") if ls else ""
def run_complete_cli(argv: list[str]) -> None:
    if len(argv) >= 2 and (out := format_completions(argv[0], compute_completions(argv[3:] if len(argv) >= 3 and argv[2] == "--" else argv[2:], argv[1]))):
        print(out, end="")
def render_completions(shell: str, cmd_name: str = "locezos") -> str:
    if shell not in ("fish", "zsh", "bash") or not cmd_name or not _CMD_NAME_RE.match(cmd_name):
        _die(f"invalid completions target ({shell!r}, {cmd_name!r})")
    ident = re.sub(r"[^A-Za-z0-9_]", "_", cmd_name)
    fn = {"fish": f"__{ident}_complete", "zsh": f"_{ident}", "bash": f"_{ident}_completions"}[shell]
    return _read(os.path.join(_PKG_DIR, "templates", "completions", f"{shell}.tmpl")).replace("__CMD__", cmd_name).replace("__FN__", fn)

def cmd_completions(ctx, args) -> None:
    cmd_name, script = (args.name or ctx.prog), render_completions(args.shell, args.name or ctx.prog)
    if not args.write:
        print(script, end="")
        return
    if args.shell != "fish":
        _die("--write updates hosts/common/etc/fish/completions/ (for bash/zsh, redirect stdout or run 'make install')")
    dst_dir = (ctx.framework_root / "hosts" / "common" / "etc" / "fish" / "completions").resolve()
    if not (dst := (dst_dir / f"{cmd_name}.fish").resolve()).is_relative_to(dst_dir):
        _die(f"invalid command name {cmd_name!r}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(script, encoding="utf-8")
    print(f"  ✦ ok    Generated {ctx.rel_display(dst)}")
