"""Single-file declarative host.toml compiler, validator, TOML serializer & legacy distiller."""

from __future__ import annotations

import argparse
import contextlib
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tomllib
from typing import Any

from . import config, ui
from .context import Context

DISTILL_INLINE_MAX_LINES, DISTILL_INLINE_MAX_BYTES = 16, 1024
_TOP_SECTIONS = ("host", "hardware", "portage", "services", "system", "users", "network", "storage", "etc")
_KEYS = {k: frozenset(v.split()) for k, v in (
    ("top", " ".join(_TOP_SECTIONS)), ("host", "arch base_profile mixins"),
    ("hw", "cpu_flags video_cards input_devices l10n make_jobs emerge_jobs v3 binhost gentoo_mirror"),
    ("portage", "packages exclude overlays use keywords mask make_conf make_defaults"),
    ("svc", "enable disable user_enable user_disable eselect"), ("etc", "content source mode"),
)}
_VALID_BINHOSTS, _VALID_MIRRORS = frozenset({"official", "ustc", "tuna", "none"}), frozenset({"official", "ustc", "tuna"})
_HW_TOK_RE, _PROF_REF_RE = re.compile(r"^[A-Za-z0-9_+-]+\Z"), re.compile(r"^[A-Za-z0-9_./:-]+\Z")
_MAKE_KEY_RE, _KW_TOK_RE = re.compile(r"^[A-Z][A-Z0-9_]*\Z"), re.compile(r"^-?(?:~?[A-Za-z0-9_-]+|\*\*|\*)\Z")
_MODE_RE, _TOML_KEY_RE = re.compile(r"^[0-7]{3,4}\Z"), re.compile(r"^[A-Za-z0-9_-]+\Z")
_ES_MOD_RE, _ES_TGT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*\Z"), re.compile(r"^[A-Za-z0-9_/][A-Za-z0-9_./@+:-]*\Z")
_URI_RE = re.compile(r"^(?:https?|git|rsync|ssh|git\+https|git\+ssh)://[^\s\x00-\x1f\x7f`$\[\];]+\Z|^git@[A-Za-z0-9._-]+:[^\s\x00-\x1f\x7f`$\[\];]+\Z")
_TOML_ESC = {"\\": "\\\\", '"': '\\"', "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}


@dataclass(frozen=True, slots=True)
class CompiledHost:
    """Deterministic native Portage + service + /etc artifacts compiled from unified host.toml."""

    host: str
    arch: str
    profile_files: dict[str, bytes]
    portage_files: dict[str, bytes]
    services: list[tuple[str, bool]]
    user_services: list[tuple[str, bool]]
    eselect: dict[str, str]
    inline_etc: dict[str, tuple[bytes, int]]
    profiles_desc_line: str
    etc_templates: frozenset[str] = frozenset()
    etc_sources: dict[str, Path] = field(default_factory=dict)


def is_unified_data(data: object) -> bool:
    return isinstance(data, dict) and isinstance(data.get("host"), dict)

def load_host_toml(host_dir: Path) -> dict[str, Any]:
    if not (ht := host_dir / "host.toml").is_file():
        return {}
    try:
        return tomllib.loads(ht.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{ht}: invalid TOML syntax ({exc})") from exc

def is_unified_host(host_dir: Path) -> bool:
    try:
        return is_unified_data(load_host_toml(host_dir))
    except (OSError, ValueError):
        return False

def _is_safe_make_val(v: object) -> bool:
    return isinstance(v, str) and not any(c in v for c in ("\n", "\r", "\x00", "`", '"', "\\")) and "$(" not in v

def unified_binhost_enabled(host_dir: Path) -> bool:
    """Return True iff host_dir has a unified host.toml that emits binrepos.conf."""
    try:
        data = load_host_toml(host_dir)
    except (OSError, ValueError):
        return False
    if not is_unified_data(data):
        return False
    hw = data.get("hardware") if isinstance(data.get("hardware"), dict) else {}
    raw_m = data["host"].get("mixins", ())
    mixins = [str(m) for m in raw_m] if isinstance(raw_m, list) else []
    binhost = str(hw["binhost"]) if "binhost" in hw else ("official" if "binpkg" in mixins else "none")
    return binhost != "none"

def _is_safe_uri(v: object) -> bool:
    return isinstance(v, str) and "$(" not in v and bool(_URI_RE.match(v))

def _is_clean_rel(raw: object) -> bool:
    return isinstance(raw, str) and bool(raw) and not raw.startswith("/") and not raw.endswith("/") and "\\" not in raw and not any(ord(c) < 0x20 or ord(c) == 0x7F for c in raw) and all(p and p not in (".", "..") for p in raw.split("/"))

def _norm_unit(raw: object) -> str | None:
    if not isinstance(raw, str) or not (u := raw.strip()) or u.startswith("-") or "/" in u or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in u):
        return None
    return u if "." in u else f"{u}.service"

def _parse_mode(raw: object) -> int | None:
    return (int(raw, 8) & 0o755) if isinstance(raw, str) and _MODE_RE.match(raw) else None

def _resolve_source(host_dir: Path, source: str) -> Path | None:
    if not _is_clean_rel(source):
        return None
    try:
        cand = (host_dir / source).resolve()
        return cand if cand.is_relative_to(host_dir.resolve()) and cand.is_file() else None
    except OSError:
        return None

def _dedup_use(flags: list[str]) -> list[str]:
    by_base = {fl.lstrip("-"): fl for fl in flags}
    return [by_base[k] for k in sorted(by_base)]

def _check_tbl(tbl: object, allowed: frozenset[str] | None, label: str, issues: list[tuple[str, str]]) -> dict | None:
    if not isinstance(tbl, dict):
        issues.append(("ERROR", f"{label} must be a TOML table"))
        return None
    if allowed is not None:
        issues.extend(("ERROR", f"{label} unknown key {k!r} (allowed: {', '.join(sorted(allowed))})") for k in sorted(set(tbl) - allowed))
    return tbl

def _check_strlist(val: object, label: str, issues: list[tuple[str, str]]) -> list[str] | None:
    if not isinstance(val, list) or any(not isinstance(x, str) for x in val):
        issues.append(("ERROR", f"{label} must be a list of strings"))
        return None
    return val

def _compute_make_conf_defaults(arch: str, hw: dict[str, Any], mixins: list[str]) -> tuple[dict[str, str], str, bool, str | None]:
    use_v3 = bool(hw.get("v3", False))
    binhost = str(hw["binhost"]) if "binhost" in hw else ("official" if "binpkg" in mixins else "none")
    jobs, ejobs, gm = int(hw.get("make_jobs", 2)), int(hw.get("emerge_jobs", min(2, int(hw.get("make_jobs", 2))))), hw.get("gentoo_mirror")
    mirrors, sync_uri = (config.BINHOST_MIRRORS[gm][1], config.BINHOST_MIRRORS[gm][2]) if gm in config.BINHOST_MIRRORS else (config.BINHOST_MIRRORS.get(binhost, config.BINHOST_MIRRORS["official"])[1], str(gm) if gm else None)
    cf = ("-march=x86-64-v3 -O2 -pipe" if (arch == "amd64" and use_v3) else "-O2 -pipe") if binhost != "none" else ("-march=native -O2 -pipe" if arch == "amd64" else "-mcpu=native -O2 -pipe")
    mc = {"COMMON_FLAGS": cf, "CFLAGS": "${COMMON_FLAGS}", "CXXFLAGS": "${COMMON_FLAGS}", "FCFLAGS": "${COMMON_FLAGS}", "FFLAGS": "${COMMON_FLAGS}", "MAKEOPTS": f"-j{jobs} -l{jobs}", "EMERGE_DEFAULT_OPTS": f"--jobs {ejobs} --load-average={jobs} --ask --verbose", "ACCEPT_LICENSE": "*", "GENTOO_MIRRORS": mirrors, "LC_MESSAGES": "C.utf8"}
    return mc, binhost, use_v3, sync_uri


def lint_unified_manifest(
    data: object, *, all_mixins: set[str] | None = None, reserved_repos: frozenset[str] | None = None, host_dir: Path | None = None
) -> list[tuple[str, str]]:
    """Validate unified host.toml sections and return [(severity, message), ...]."""
    if not isinstance(data, dict):
        return [("ERROR", "host.toml root must be a TOML table")]
    if "host" not in data:
        return []
    issues: list[tuple[str, str]] = [("ERROR", f"unknown top-level section [{k}] (allowed: {', '.join(_TOP_SECTIONS)})") for k in sorted(set(data) - _KEYS["top"])]
    add, arch = issues.append, None
    if (htbl := _check_tbl(data["host"], _KEYS["host"], "[host]", issues)) is not None:
        if "arch" not in htbl:
            add(("ERROR", "[host] missing required key 'arch'"))
        elif not isinstance(htbl["arch"], str) or htbl["arch"] not in config.VALID_ARCHES:
            add(("ERROR", f"[host] invalid arch {htbl['arch']!r} (expected {', '.join(config.VALID_ARCHES)})"))
        else:
            arch = htbl["arch"]
        if "base_profile" in htbl and (not isinstance(bp := htbl["base_profile"], str) or not bp or ".." in bp or not _PROF_REF_RE.match(bp)):
            add(("ERROR", f"[host] invalid base_profile {htbl['base_profile']!r}"))
        if "mixins" in htbl and (mx := _check_strlist(htbl["mixins"], "[host] mixins", issues)) is not None:
            seen_m: set[str] = set()
            for m in mx:
                if not config.REPO_NAME_RE.match(m):
                    add(("ERROR", f"[host] invalid mixin name {m!r}"))
                else:
                    if all_mixins is not None and m not in all_mixins:
                        add(("ERROR", f"[host] unknown mixin {m!r}"))
                    if m in seen_m:
                        add(("WARN", f"[host] duplicate mixin {m!r}"))
                    seen_m.add(m)
    if "hardware" in data and (hw := _check_tbl(data["hardware"], _KEYS["hw"], "[hardware]", issues)) is not None:
        for lk in ("cpu_flags", "video_cards", "input_devices", "l10n"):
            if lk in hw and (not isinstance(lv := hw[lk], list) or any(not isinstance(x, str) or not _HW_TOK_RE.match(x) for x in lv)):
                add(("ERROR", f"[hardware] invalid {lk} {hw[lk]!r}"))
        mj, ej = hw.get("make_jobs"), hw.get("emerge_jobs")
        mj_ok = "make_jobs" in hw and not isinstance(mj, bool) and isinstance(mj, int) and mj >= 1
        if "make_jobs" in hw and not mj_ok:
            add(("ERROR", f"[hardware] invalid make_jobs {mj!r} (expected integer >= 1)"))
        if "emerge_jobs" in hw:
            if isinstance(ej, bool) or not isinstance(ej, int) or ej < 1:
                add(("ERROR", f"[hardware] invalid emerge_jobs {ej!r} (expected integer >= 1)"))
            elif (eff_mj := mj if mj_ok else (2 if "make_jobs" not in hw else None)) is not None and ej > eff_mj:
                add(("ERROR", f"[hardware] emerge_jobs ({ej}) must be <= make_jobs ({eff_mj})"))
        if "v3" in hw and (not isinstance(hw["v3"], bool) or (hw["v3"] and arch == "arm64")):
            add(("ERROR", "[hardware] v3 = true is invalid on arm64" if isinstance(hw["v3"], bool) else f"[hardware] invalid v3 {hw['v3']!r} (expected boolean)"))
        if "binhost" in hw and (not isinstance(hw["binhost"], str) or hw["binhost"] not in _VALID_BINHOSTS):
            add(("ERROR", f"[hardware] invalid binhost {hw['binhost']!r}"))
        if "gentoo_mirror" in hw and (not isinstance(gm := hw["gentoo_mirror"], str) or (gm not in _VALID_MIRRORS and not _is_safe_uri(gm))):
            add(("ERROR", f"[hardware] invalid gentoo_mirror {hw['gentoo_mirror']!r}"))
    if "portage" in data and (pt := _check_tbl(data["portage"], _KEYS["portage"], "[portage]", issues)) is not None:
        reserved = reserved_repos if reserved_repos is not None else frozenset({"DEFAULT", "gentoo", "locezos"})
        if "packages" in pt and (pv := _check_strlist(pt["packages"], "[portage] packages", issues)) is not None:
            issues.extend(("ERROR", f"[portage] invalid package atom {it!r}") for it in pv for _, sep, ov in [it.partition("::")] if it.startswith("-") or "*" in it or not config.ATOM_RE.match(it) or (sep and not config.REPO_NAME_RE.match(ov)))
        for lk in ("exclude", "mask"):
            if lk in pt and (lv := _check_strlist(pt[lk], f"[portage] {lk}", issues)) is not None:
                issues.extend(("ERROR", f"[portage] invalid {lk} atom {a!r}") for a in lv if a.startswith("-") or "*" in a or "::" in a or not config.ATOM_RE.match(a))
        if "overlays" in pt and (ovt := _check_tbl(pt["overlays"], None, "[portage.overlays]", issues)) is not None:
            for nm, uri in ovt.items():
                if not isinstance(nm, str) or not config.REPO_NAME_RE.match(nm) or nm in reserved:
                    add(("ERROR", f"[portage.overlays] invalid or reserved overlay name {nm!r}"))
                if uri != "auto" and not _is_safe_uri(uri):
                    add(("ERROR", f"[portage.overlays.{nm}] invalid URI {uri!r}"))
        if "use" in pt and (ut := _check_tbl(pt["use"], None, "[portage.use]", issues)) is not None:
            for a, fls in ut.items():
                if not isinstance(a, str) or a.startswith("-") or "*" in a or ":" in a or not config.ATOM_RE.match(a):
                    add(("ERROR", f"[portage.use] invalid atom {a!r} (no '*/*' or ':')"))
                if not isinstance(fls, list) or not fls or any(not isinstance(f, str) or ":" in f or not config.USE_FLAG_RE.match(f) for f in fls):
                    add(("ERROR", f"[portage.use.{a}] invalid USE flags {fls!r}"))
        if "keywords" in pt and (kt := _check_tbl(pt["keywords"], None, "[portage.keywords]", issues)) is not None:
            for a, kv in kt.items():
                if not (isinstance(a, str) and ((a.startswith("*/*::") and config.REPO_NAME_RE.match(a[5:])) or (not a.startswith("-") and "*" not in a and config.ATOM_RE.match(a)))):
                    add(("ERROR", f"[portage.keywords] invalid atom {a!r}"))
                toks = [kv] if isinstance(kv, str) else (kv if isinstance(kv, list) else None)
                if not toks or any(not isinstance(t, str) or not _KW_TOK_RE.match(t) for t in toks):
                    add(("ERROR", f"[portage.keywords.{a}] invalid keyword value {kv!r}"))
        for mk in ("make_conf", "make_defaults"):
            if mk in pt and (mt := _check_tbl(pt[mk], None, f"[portage.{mk}]", issues)) is not None:
                for k, v in mt.items():
                    if not isinstance(k, str) or not _MAKE_KEY_RE.match(k):
                        add(("ERROR", f"[portage.{mk}] invalid variable name {k!r}"))
                    if not _is_safe_make_val(v):
                        add(("ERROR", f"[portage.{mk}.{k}] unsafe or non-string value {v!r}"))
    if "services" in data and (sv := _check_tbl(data["services"], _KEYS["svc"], "[services]", issues)) is not None:
        sets: dict[str, set[str]] = {}
        for sk in ("enable", "disable", "user_enable", "user_disable"):
            if sk in sv:
                if not isinstance(lv := sv[sk], list):
                    add(("ERROR", f"[services] {sk} must be a list of strings"))
                else:
                    sets[sk] = set()
                    for ru in lv:
                        sets[sk].add(nu) if (nu := _norm_unit(ru)) is not None else add(("ERROR", f"[services.{sk}] invalid systemd unit {ru!r}"))
        for ek, dk in (("enable", "disable"), ("user_enable", "user_disable")):
            issues.extend(("ERROR", f"[services] unit {u!r} listed in both {ek} and {dk}") for u in sorted(sets.get(ek, set()) & sets.get(dk, set())))
        if "eselect" in sv and (es := _check_tbl(sv["eselect"], None, "[services.eselect]", issues)) is not None:
            for mod, tgt in es.items():
                if not isinstance(mod, str) or not _ES_MOD_RE.match(mod):
                    add(("ERROR", f"[services.eselect] invalid module {mod!r}"))
                if not isinstance(tgt, str) or not _ES_TGT_RE.match(tgt):
                    add(("ERROR", f"[services.eselect.{mod}] invalid target {tgt!r}"))
    if "etc" in data and (et := _check_tbl(data["etc"], None, "[etc]", issues)) is not None:
        seen_t: set[str] = set()
        for rrel, ent in et.items():
            if not _is_clean_rel(rrel) or not _is_clean_rel(trel := (rrel[:-5] if rrel.endswith(".tmpl") else rrel)):
                add(("ERROR", f"[etc.{rrel!r}] invalid relative /etc path"))
                continue
            if trel in seen_t:
                add(("ERROR", f"[etc.{rrel!r}] duplicate target /etc/{trel}"))
            seen_t.add(trel)
            if isinstance(ent, str) or (etbl := _check_tbl(ent, _KEYS["etc"], f"[etc.{rrel!r}]", issues)) is None:
                continue
            hc, hs = ("content" in etbl), ("source" in etbl)
            if hc == hs:
                add(("ERROR", f"[etc.{rrel!r}] {'cannot set both' if hc else 'must specify one of'} 'content' and 'source'"))
            if hc and not isinstance(etbl["content"], str):
                add(("ERROR", f"[etc.{rrel!r}] 'content' must be a string"))
            if hs and (not _is_clean_rel(srel := etbl["source"]) or (host_dir is not None and _resolve_source(host_dir, srel) is None)):
                add(("ERROR", f"[etc.{rrel!r}] {'invalid relative' if not _is_clean_rel(srel) else 'missing or escaping'} 'source' {srel!r}"))
            if "mode" in etbl and _parse_mode(etbl["mode"]) is None:
                add(("ERROR", f"[etc.{rrel!r}] invalid octal mode {etbl['mode']!r}"))
    return issues


def extract_service_entries(data: dict, *, user: bool = False) -> list[tuple[str, bool]]:
    if not isinstance(sv := data.get("services"), dict):
        return []
    merged: dict[str, bool] = {}
    for k, wd in (("user_enable", False), ("user_disable", True)) if user else (("enable", False), ("disable", True)):
        if isinstance(raw_l := sv.get(k), list):
            merged.update((u, wd) for it in raw_l if (u := _norm_unit(it)) is not None)
    return list(merged.items())

def resolve_etc_entries(data: dict, host_dir: Path) -> list[tuple[str, bytes | None, int, bool, Path | None]]:
    """Resolve [etc."<rel>"] entries to (target_rel, inline_bytes|None, mode, is_tmpl, source_path|None)."""
    if not isinstance(et := data.get("etc"), dict):
        return []
    out: list[tuple[str, bytes | None, int, bool, Path | None]] = []
    for rrel, ent in sorted(et.items()):
        if not _is_clean_rel(rrel) or not _is_clean_rel(trel := (rrel[:-5] if (rt := rrel.endswith(".tmpl")) else rrel)):
            raise ValueError(f"invalid [etc] path {rrel!r}")
        if isinstance(ent, str):
            out.append((trel, ent.encode("utf-8"), 0o644, rt, None))
            continue
        if not isinstance(ent, dict) or ("content" in ent) == ("source" in ent):
            raise ValueError(f"[etc.{rrel!r}] must specify exactly one of 'content' or 'source'")
        exp_m = _parse_mode(ent["mode"]) if "mode" in ent else None
        if "mode" in ent and exp_m is None:
            raise ValueError(f"[etc.{rrel!r}] invalid mode {ent['mode']!r}")
        if "content" in ent:
            if not isinstance(ent["content"], str):
                raise ValueError(f"[etc.{rrel!r}] 'content' must be a string")
            out.append((trel, ent["content"].encode("utf-8"), 0o644 if exp_m is None else exp_m, rt, None))
        else:
            if (src_p := _resolve_source(host_dir, srel := ent["source"])) is None:
                raise ValueError(f"[etc.{rrel!r}] source {srel!r} missing or escapes {host_dir}")
            out.append((trel, None, (stat.S_IMODE(src_p.stat().st_mode) & 0o755) if exp_m is None else exp_m, rt or srel.endswith(".tmpl"), src_p))
    return out

def _lookup_overlay(ctx: Context, name: str, overlay_uris: dict[str, str] | None) -> tuple[str, str]:
    if overlay_uris and name in overlay_uris:
        if not _is_safe_uri(u := overlay_uris[name]):
            raise ValueError(f"unsafe overlay URI for {name!r}: {u!r}")
        return ("rsync" if u.startswith("rsync://") else "git"), u
    xml_p = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "eselect-repo" / "repositories.xml"
    if xml_p.is_file():
        import xml.etree.ElementTree as ET
        with contextlib.suppress(Exception):
            for r in ET.fromstring(xml_p.read_text(encoding="utf-8", errors="replace")).findall("repo"):
                if (r.findtext("name") or "").strip() == name:
                    srcs = [(s.attrib.get("type", "").strip(), (s.text or "").strip()) for s in r.findall("source")]
                    if (hit := next(((t, u) for pf in ("git", "mercurial", "rsync", "svn") for t, u in srcs if t == pf and u), None) or next(((t, u) for t, u in srcs if t and u), None)) and _is_safe_uri(hit[1]):
                        return hit
    for cdir in reversed(ctx.common_dirs):
        if (kv := _parse_ini_sections(cdir / "repos.conf" / f"{name}.conf").get(name)) and (u := kv.get("sync-uri")):
            return kv.get("sync-type", "git"), u
    raise ValueError(f"cannot resolve overlay '{name}' = 'auto' offline (pass overlay_uris or explicit URI)")


def compile_host_manifest(ctx: Context, host_name: str, data: dict[str, Any], *, overlay_uris: dict[str, str] | None = None) -> CompiledHost:
    """Deterministically compile unified host.toml into Portage, service, eselect & /etc artifacts."""
    if not host_name or host_name == "common" or not config.HOST_NAME_RE.match(host_name):
        raise ValueError(f"invalid host name {host_name!r}")
    if not is_unified_data(data):
        raise ValueError(f"host {host_name!r} manifest does not define a [host] table")
    host_dir = ctx.garden_root / "hosts" / host_name
    has_src = isinstance(data.get("etc"), dict) and any(isinstance(v, dict) and "source" in v for v in data["etc"].values())
    if errs := [m for s, m in lint_unified_manifest(data, reserved_repos=ctx.reserved_repos, host_dir=host_dir if has_src else None) if s == "ERROR"]:
        raise ValueError("invalid unified host.toml: " + "; ".join(errs))

    hdr, htbl = f"# Generated by LocezOS from hosts/{host_name}/host.toml", data["host"]
    arch, hw, pt = str(htbl["arch"]), data.get("hardware") or {}, data.get("portage") or {}
    mixins = list(dict.fromkeys(str(m) for m in htbl.get("mixins", ())))
    mrefs = [(f"{ctx.garden_repo_name}:mixins/{m}" if (ctx.garden_root / "profiles/mixins" / m).is_dir() else f"{ctx.repo_dst.name}:mixins/{m}") if ctx.is_split_garden else f"../../mixins/{m}" for m in mixins]
    pfiles: dict[str, bytes] = {"parent": ("\n".join([hdr, str(htbl.get("base_profile") or config.BASE_PROFILE[arch]), *mrefs]) + "\n").encode("utf-8")}
    atoms, imp_kw = [f"-{ex}" for ex in (pt.get("exclude") or ())], []
    for it in pt.get("packages") or ():
        atom, _, ov = it.partition("::")
        atoms.append(atom)
        if ov and ov != "gentoo":
            imp_kw.append((atom, ov))
    pfiles["packages"] = ("\n".join([hdr, *sorted(set(atoms))]) + "\n").encode("utf-8")
    md = {**({"CPU_FLAGS_X86" if arch == "amd64" else "CPU_FLAGS_ARM": " ".join(hw["cpu_flags"])} if hw.get("cpu_flags") else {}), **{mk: "-* " + " ".join(hw[hk]) for hk, mk in (("video_cards", "VIDEO_CARDS"), ("input_devices", "INPUT_DEVICES"), ("l10n", "L10N")) if hw.get(hk)}, **dict(sorted((pt.get("make_defaults") or {}).items()))}
    pfiles["make.defaults"] = ("\n".join([hdr, *(f'{k}="{v}"' for k, v in md.items())]) + "\n").encode("utf-8")
    if use_m := pt.get("use"):
        pfiles["package.use"] = ("\n".join([hdr, *(f"{a} {' '.join(_dedup_use(f))}" for a, f in sorted(use_m.items()))]) + "\n").encode("utf-8")
    if mask_l := pt.get("mask"):
        pfiles["package.mask"] = ("\n".join([hdr, *sorted(set(mask_l))]) + "\n").encode("utf-8")

    mc, binhost, use_v3, sync_uri = _compute_make_conf_defaults(arch, hw, mixins)
    extra_mc = pt.get("make_conf") or {}
    mc = {**{k: extra_mc.get(k, v) for k, v in mc.items()}, **{k: v for k, v in sorted(extra_mc.items()) if k not in mc}}
    port_f: dict[str, bytes] = {"make.conf": ("\n".join([hdr, f"# Compiler & Parallelism ({host_name} · {'x86_64' if arch == 'amd64' else 'aarch64'})", *(f'{k}="{v}"' for k, v in mc.items())]) + "\n").encode("utf-8")}
    if binhost != "none":
        var = "arm64" if arch == "arm64" else ("x86-64-v3" if use_v3 else "x86-64")
        port_f["binrepos.conf/gentoo.conf"] = f"{hdr}\n[gentoobinhost]\npriority = 1\nsync-uri = {config.BINHOST_MIRRORS[binhost][0]}/releases/{arch}/binpackages/23.0/{var}\n".encode("utf-8")
    if sync_uri:
        port_f["repos.conf/gentoo.conf"] = f"{hdr}\n[DEFAULT]\nmain-repo = gentoo\n\n[gentoo]\nlocation = /var/db/repos/gentoo\nsync-type = git\nsync-uri = {sync_uri}\n".encode("utf-8")
    for ov, ruri in sorted((pt.get("overlays") or {}).items()):
        st, su = _lookup_overlay(ctx, ov, overlay_uris) if ruri == "auto" else (("rsync" if ruri.startswith("rsync://") else "git"), ruri)
        port_f[f"repos.conf/{ov}.conf"] = f"{hdr}\n[{ov}]\nlocation = /var/db/repos/{ov}\nsync-type = {st}\nsync-uri = {su}\nauto-sync = yes\n".encode("utf-8")
    kws = {a: ([v] if isinstance(v, str) else list(v)) for a, v in (pt.get("keywords") or {}).items()}
    for a, ov in imp_kw:
        if f"{a}::{ov}" not in kws and f"*/*::{ov}" not in kws:
            kws[f"{a}::{ov}"] = [f"~{arch}"]
    if kws:
        port_f["package.accept_keywords/00-overlays"] = ("\n".join([hdr, "# Declared package keywords from host.toml", *(f"{a} {' '.join(ks)}" for a, ks in sorted(kws.items()))]) + "\n").encode("utf-8")

    inline_etc, etc_tmpls, etc_srcs = {}, set(), {}
    for trel, rbytes, mode, is_t, src_p in resolve_etc_entries(data, host_dir):
        inline_etc[trel] = (rbytes if rbytes is not None else src_p.read_bytes(), mode)  # type: ignore[union-attr]
        if is_t:
            etc_tmpls.add(trel)
        if src_p is not None:
            etc_srcs[trel] = src_p
    return CompiledHost(host_name, arch, pfiles, port_f, extract_service_entries(data, user=False), extract_service_entries(data, user=True), dict(sorted(((data.get("services") or {}).get("eselect") or {}).items())), inline_etc, f"{arch:<7} hosts/{host_name:<15} exp", frozenset(etc_tmpls), etc_srcs)


def _toml_bstr(s: str) -> str:
    return '"' + "".join(_TOML_ESC.get(c, f"\\u{ord(c):04x}" if ord(c) < 0x20 or ord(c) == 0x7F else c) for c in s) + '"'

def _toml_str(s: str) -> str:
    if "\n" in s and "\r" not in s and not any((ord(c) < 0x20 and c not in ("\n", "\t")) or ord(c) == 0x7F for c in s):
        esc = re.sub(r'"{3,}|"+\Z', lambda m: '\\"' * len(m.group(0)), s.replace("\\", "\\\\"))
        return f'"""\n{esc}"""'
    return _toml_bstr(s)

def _toml_key(k: object) -> str:
    return sk if _TOML_KEY_RE.match(sk := str(k)) else _toml_bstr(sk)

def _toml_val(v: object) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_val(x) for x in v) + "]"
    return ("{ " + ", ".join(f"{_toml_key(k)} = {_toml_val(x)}" for k, x in v.items()) + " }") if isinstance(v, dict) else (v.isoformat() if hasattr(v, "isoformat") else _toml_str(str(v)))

def _emit_table(lines: list[str], prefix: str, tbl: dict[str, Any], *, order: tuple[str, ...] = ()) -> None:
    keys = [*(k for k in order if k in tbl), *(k for k in tbl if k not in order)]
    scalars, subs = [(k, tbl[k]) for k in keys if not isinstance(tbl[k], dict)], [(k, tbl[k]) for k in keys if isinstance(tbl[k], dict)]
    if prefix and (scalars or not subs):
        lines.extend([*([""] if lines and lines[-1] else []), f"[{prefix}]"])
    lines.extend(f"{_toml_key(k)} = {_toml_val(v)}" for k, v in scalars)
    for k, v in subs:
        _emit_table(lines, f"{prefix}.{_toml_key(k)}" if prefix else _toml_key(k), v)

def dump_host_toml(data: dict[str, Any]) -> str:
    """Losslessly and deterministically serialize a unified host.toml dict to readable TOML."""
    lines: list[str] = []
    _emit_table(lines, "", data, order=_TOP_SECTIONS)
    text = "\n".join(lines).rstrip("\n") + "\n"
    if tomllib.loads(text) != data:
        raise ValueError("TOML serialization round-trip verification failed")
    return text


def _parse_shell_vars(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    out, lines, i = {}, path.read_text(encoding="utf-8", errors="replace").splitlines(), 0
    while i < len(lines):
        s, i = lines[i].strip(), i + 1
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, rhs = (x.strip() for x in s.split("=", 1))
        if not _MAKE_KEY_RE.match(k):
            continue
        if rhs and rhs[0] in ('"', "'"):
            q, buf = rhs[0], rhs[1:]
            while q not in buf and i < len(lines):
                buf, i = buf + " " + lines[i].strip(), i + 1
            out[k] = buf.split(q, 1)[0]
        else:
            out[k] = rhs.split("#", 1)[0].strip()
    return out

def _parse_ini_sections(path: Path) -> dict[str, dict[str, str]]:
    if not path.is_file():
        return {}
    out, sec = {}, None
    for s in config.read_entries(path):
        if s.startswith("[") and s.endswith("]"):
            out.setdefault(sec := s[1:-1].strip(), {})
        elif sec and "=" in s and not s.startswith(";"):
            k, v = (x.strip() for x in s.split("=", 1))
            out[sec][k.lower()] = v
    return out

def _read_profile_entries(path: Path) -> list[str]:
    return [ln for f in ([path] if path.is_file() else (sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else ())) for ln in config.read_entries(f)]

def _verify_distill_parity(ctx: Context, host_name: str, data: dict[str, Any]) -> CompiledHost:
    compiled = compile_host_manifest(ctx, host_name, data)
    dump_host_toml(data)
    pdir, hdir = ctx.garden_root / "profiles/hosts" / host_name, ctx.garden_root / "hosts" / host_name
    if (pdir / "parent").is_file() and (lm := list(dict.fromkeys(ln.split("mixins/", 1)[1] for ln in config.read_entries(pdir / "parent") if "mixins/" in ln))) != (cm := [ln.split("mixins/", 1)[1] for ln in compiled.profile_files["parent"].decode("utf-8").splitlines() if not ln.startswith("#") and "mixins/" in ln]):
        raise ValueError(f"distill parity mismatch on mixins: legacy={lm} vs compiled={cm}")
    if (pdir / "packages").is_file() and (lp := set(config.read_entries(pdir / "packages"))) != (cp := {ln for ln in compiled.profile_files["packages"].decode("utf-8").splitlines() if ln.strip() and not ln.startswith("#")}):
        raise ValueError(f"distill parity mismatch on packages: legacy={sorted(lp)} vs compiled={sorted(cp)}")
    for fn, csvcs in (("services", compiled.services), ("user-services", compiled.user_services)):
        if (lmap := {nu: raw.startswith("-") for raw in config.read_entries(hdir / fn) if (nu := _norm_unit(raw[1:] if raw.startswith("-") else raw))}) != dict(csvcs):
            raise ValueError(f"distill parity mismatch on {fn}: legacy={lmap} vs compiled={dict(csvcs)}")
    if (les := {p[0]: p[1] for e in config.read_entries(hdir / "eselect") if len(p := e.split(None, 1)) == 2}) != compiled.eselect:
        raise ValueError(f"distill parity mismatch on eselect: legacy={les} vs compiled={compiled.eselect}")
    return compiled


def distill_legacy_host(ctx: Context, host_name: str) -> dict[str, Any]:
    """Extract a classic multi-file host into a verified unified host.toml dictionary."""
    if not host_name or host_name == "common" or not config.HOST_NAME_RE.match(host_name):
        raise ValueError(f"invalid host name {host_name!r}")
    hdir, pdir = ctx.garden_root / "hosts" / host_name, ctx.garden_root / "profiles/hosts" / host_name
    if not hdir.is_dir():
        raise ValueError(f"host directory does not exist: {hdir}")
    if not (pdir / "parent").is_file():
        if is_unified_host(hdir):
            data = load_host_toml(hdir)
            compile_host_manifest(ctx, host_name, data)
            return data
        raise ValueError(f"missing legacy profile parent: {pdir / 'parent'}")

    existing, plines = load_host_toml(hdir), config.read_entries(pdir / "parent")
    base_prof = next((ln for ln in plines if "mixins/" not in ln), "")
    mixins = list(dict.fromkeys(ln.split("mixins/", 1)[1] for ln in plines if "mixins/" in ln))
    arch = next((p[0] for ln in config.read_entries(ctx.garden_root / "profiles/profiles.desc") if len(p := ln.split()) >= 2 and p[1] == f"hosts/{host_name}" and p[0] in config.VALID_ARCHES), None) or next((a for a in config.VALID_ARCHES if f"/{a}/" in base_prof), "amd64")
    host_sec: dict[str, Any] = {"arch": arch, **({"base_profile": base_prof} if base_prof and base_prof != config.BASE_PROFILE[arch] else {}), "mixins": mixins}
    hw_sec, pt_sec, extra_md = {}, {}, {}
    for k, v in _parse_shell_vars(pdir / "make.defaults").items():
        if k in ("CPU_FLAGS_X86", "CPU_FLAGS_ARM") and (t := v.split()) and all(_HW_TOK_RE.match(x) for x in t):
            hw_sec["cpu_flags"] = t
        elif k in ("VIDEO_CARDS", "INPUT_DEVICES", "L10N") and v.startswith("-*") and (t := v[2:].split()) and all(_HW_TOK_RE.match(x) for x in t):
            hw_sec[k.lower()] = t
        elif _is_safe_make_val(v):
            extra_md[k] = v
    if extra_md:
        pt_sec["make_defaults"] = dict(sorted(extra_md.items()))
    if pkgs := sorted({a for a in config.read_entries(pdir / "packages") if not a.startswith("-")}):
        pt_sec["packages"] = pkgs
    if excls := sorted({a[1:] for a in config.read_entries(pdir / "packages") if a.startswith("-")}):
        pt_sec["exclude"] = excls
    use_m: dict[str, dict[str, str]] = {}
    for ln in _read_profile_entries(pdir / "package.use"):
        if len(p := ln.split()) >= 2:
            use_m.setdefault(p[0], {}).update({f.lstrip("-"): f for f in p[1:]})
    if use_m:
        pt_sec["use"] = {a: [m[k] for k in sorted(m)] for a, m in sorted(use_m.items())}
    if masks := sorted(set(_read_profile_entries(pdir / "package.mask"))):
        pt_sec["mask"] = masks
    if (bdir := hdir / "binrepos.conf").is_dir():
        for cf in sorted(bdir.glob("*.conf")):
            for kv in _parse_ini_sections(cf).values():
                if u := kv.get("sync-uri", ""):
                    if m := next((nm for nm, (bu, _, _) in config.BINHOST_MIRRORS.items() if u.startswith(bu)), None):
                        hw_sec["binhost"] = m
                    if "/x86-64-v3" in u and arch == "amd64":
                        hw_sec["v3"] = True
    elif "binpkg" in mixins:
        hw_sec["binhost"] = "none"
    ovs: dict[str, str] = {}
    for cf in (sorted((hdir / "repos.conf").glob("*.conf")) if (hdir / "repos.conf").is_dir() else ()):
        for sec, kv in _parse_ini_sections(cf).items():
            if u := kv.get("sync-uri", ""):
                if sec == "gentoo":
                    hw_sec["gentoo_mirror"] = next((m for m, (_, _, gu) in config.BINHOST_MIRRORS.items() if gu == u), u)
                elif sec not in ctx.reserved_repos and config.REPO_NAME_RE.match(sec) and _is_safe_uri(u):
                    ovs[sec] = u
    if ovs:
        pt_sec["overlays"] = dict(sorted(ovs.items()))
    mc_vars = _parse_shell_vars(hdir / "make.conf")
    if (m := re.search(r"-j(\d+)", mc_vars.get("MAKEOPTS", ""))) and (j := int(m.group(1))) >= 1:
        hw_sec["make_jobs"] = j
    if (m := re.search(r"--jobs[= ](\d+)", mc_vars.get("EMERGE_DEFAULT_OPTS", ""))) and (ej := int(m.group(1))) >= 1 and ej <= hw_sec.get("make_jobs", 2):
        hw_sec["emerge_jobs"] = ej
    if "-march=x86-64-v3" in mc_vars.get("COMMON_FLAGS", "") and arch == "amd64":
        hw_sec["v3"] = True
    std_mc, _, _, _ = _compute_make_conf_defaults(arch, hw_sec, mixins)
    if extra_mc := {k: v for k, v in sorted(mc_vars.items()) if std_mc.get(k) != v and _is_safe_make_val(v)}:
        pt_sec["make_conf"] = extra_mc
    kw_files = [p for p in sorted((hdir / "package.accept_keywords").rglob("*")) if p.is_file() and p.name != "zz-autounmask"] if (hdir / "package.accept_keywords").is_dir() else []
    if (pkf := pdir / "package.accept_keywords").is_file():
        kw_files.append(pkf)
    kw_m = {p[0]: (p[1] if len(p) == 2 else p[1:]) for kf in kw_files for ln in config.read_entries(kf) if len(p := ln.split()) >= 2}
    if kw_m:
        pt_sec["keywords"] = dict(sorted(kw_m.items()))
    svc_sec: dict[str, Any] = {}
    for fn, ek, dk in (("services", "enable", "disable"), ("user-services", "user_enable", "user_disable")):
        smap = {nu: raw.startswith("-") for raw in config.read_entries(hdir / fn) if (nu := _norm_unit(raw[1:] if raw.startswith("-") else raw))}
        for k, vals in ((ek, [u for u, d in smap.items() if not d]), (dk, [u for u, d in smap.items() if d])):
            if vals:
                svc_sec[k] = vals
    if es := {p[0]: p[1] for e in config.read_entries(hdir / "eselect") if len(p := e.split(None, 1)) == 2}:
        svc_sec["eselect"] = dict(sorted(es.items()))
    etc_sec: dict[str, Any] = {}
    if (ed := hdir / "etc").is_dir():
        for fp in sorted(p for p in ed.rglob("*") if p.is_file() and not p.is_symlink()):
            rel_s, raw_b, mode, txt = fp.relative_to(ed).as_posix(), fp.read_bytes(), stat.S_IMODE(fp.stat().st_mode) & 0o755, None
            if len(raw_b) <= DISTILL_INLINE_MAX_BYTES and b"\x00" not in raw_b:
                with contextlib.suppress(UnicodeDecodeError):
                    if len((cand := raw_b.decode("utf-8")).splitlines()) <= DISTILL_INLINE_MAX_LINES:
                        txt = cand
            etc_sec[rel_s] = ({"content": txt, **({"mode": f"0{mode:o}"} if mode != 0o644 else {})} if txt is not None else {"source": f"etc/{rel_s}"})
    result = {"host": host_sec, **{k: v for k, v in (("hardware", hw_sec), ("portage", pt_sec), ("services", svc_sec)) if v}, **{k: existing[k] for k in ("system", "users", "network", "storage") if k in existing}, **({"etc": etc_sec} if etc_sec else {})}
    _verify_distill_parity(ctx, host_name, result)
    return result


def _prune_legacy_host_files(ctx: Context, host_name: str, data: dict[str, Any]) -> list[str]:
    hdir, pdir = ctx.garden_root / "hosts" / host_name, ctx.garden_root / "profiles/hosts" / host_name
    protected = {(hdir / e["source"]).resolve() for e in (data.get("etc") or {}).values() if isinstance(e, dict) and isinstance(e.get("source"), str)}
    pruned: list[str] = []
    if pdir.is_dir():
        shutil.rmtree(pdir)
        pruned.append(ctx.rel_display(pdir))
    if (desc := ctx.garden_root / "profiles/profiles.desc").is_file():
        old = desc.read_text(encoding="utf-8").splitlines()
        kept = [ln for ln in old if not (len(p := ln.split()) >= 2 and not ln.lstrip().startswith("#") and p[1] == f"hosts/{host_name}")]
        if len(kept) != len(old):
            desc.write_text(("\n".join(kept) + "\n") if kept else "", encoding="utf-8")
    for rel in ("make.conf", "services", "user-services", "eselect", "package.accept_keywords/00-overlays"):
        if (p := hdir / rel).is_file() and p.resolve() not in protected:
            p.unlink()
            pruned.append(ctx.rel_display(p))
    if (bdir := hdir / "binrepos.conf").is_dir():
        shutil.rmtree(bdir)
        pruned.append(ctx.rel_display(bdir))
    for fp in [*(sorted((hdir / "repos.conf").glob("*.conf")) if (hdir / "repos.conf").is_dir() else ()), *(sorted((p for p in (hdir / "etc").rglob("*") if p.is_file() and not p.is_symlink()), reverse=True) if (hdir / "etc").is_dir() else ())]:
        if fp.resolve() not in protected:
            fp.unlink()
            pruned.append(ctx.rel_display(fp))
    for sub in ("etc", "repos.conf", "package.accept_keywords"):
        if (sdir := hdir / sub).is_dir():
            for d in sorted((p for p in [sdir, *sdir.rglob("*")] if p.is_dir()), reverse=True):
                if not any(d.iterdir()):
                    d.rmdir()
    return pruned

def cmd_distill(ctx: Context, args: argparse.Namespace) -> None:
    """CLI handler for distilling a classic multi-file host into unified hosts/<host>/host.toml."""
    if not (host := getattr(args, "host", None)):
        ui.die("missing target host (pass --host <name>)")
    dry_run, show_c, prune, as_json, out_arg = bool(getattr(args, "dry_run", False)), bool(getattr(args, "show_compiled", False)), bool(getattr(args, "prune_legacy", False)), bool(getattr(args, "json", False)), getattr(args, "out", None)
    default_out = (ctx.garden_root / "hosts" / host / "host.toml").resolve()
    out_path = Path(out_arg).expanduser().resolve() if out_arg else default_out
    if prune and out_arg and out_path != default_out:
        ui.die("--prune-legacy can only be used when writing to hosts/<host>/host.toml")
    try:
        data = distill_legacy_host(ctx, host)
        toml_text, compiled = dump_host_toml(data), compile_host_manifest(ctx, host, data)
    except ValueError as exc:
        ui.die(str(exc))
        raise AssertionError
    etc_t = data.get("etc") or {}
    inlined = sorted(k for k, v in etc_t.items() if isinstance(v, str) or (isinstance(v, dict) and "content" in v))
    sourced = sorted(k for k, v in etc_t.items() if isinstance(v, dict) and "source" in v)
    pruned: list[str] = []
    if not dry_run:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(toml_text, encoding="utf-8")
        if prune:
            pruned = _prune_legacy_host_files(ctx, host, data)
    if as_json:
        print(json.dumps({"host": host, "out": str(out_path), "dry_run": dry_run, "toml": toml_text, "compiled_files": sorted([*(f"profile/{k}" for k in compiled.profile_files), *(f"portage/{k}" for k in compiled.portage_files)]), "inlined_etc": inlined, "sourced_etc": sourced, "pruned": pruned}, indent=2, ensure_ascii=False))
        return
    ui.banner(f"✿ {ctx.brand} · Distill ✦ host: {host} [{'preview' if dry_run else 'written'}]")
    print(toml_text, end="") if dry_run else ui.ok(f"Wrote unified manifest -> {ctx.rel_display(out_path)} ({len(inlined)} inlined /etc, {len(sourced)} sourced /etc)")
    if pruned:
        ui.ok(f"Pruned {len(pruned)} legacy file(s) (preserved secrets/, kernel/, veil.pub & sourced files)")
    if show_c:
        for grp, fmap in (("Compiled profile", compiled.profile_files), ("Compiled /etc/portage", compiled.portage_files)):
            ui.heading(grp)
            for rel, payload in sorted(fmap.items()):
                print(ui.paint("star", f"--- {rel} ---"))
                print(payload.decode("utf-8", errors="replace"), end="")
