"""Composable domain strategies for LocezOS property-based & stateful tests (stdlib only).

Covers Portage atoms, USE flags, profile files, mixin DAG/cycle graphs, `host.toml` / `garden.toml`,
`/etc` trees & ownership manifests, systemd units & `systemctl show`, hardware `/proc`+`/sys` &
`hardware.toml`, CLI `mix use` / completion inputs, Unicode/CJK TUI text, SSH deploy & git porcelain v2.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from locezos.context import Context

from prop_engine import (
    Strategy,
    booleans,
    builds,
    dicts,
    fixed_dicts,
    floats,
    integers,
    just,
    lists,
    one_of,
    optional,
    sampled_from,
    sets,
    text,
    tuples,
    weighted_one_of,
)

# ---------------------------------------------------------------------------
# Alphabets & Constants
# ---------------------------------------------------------------------------

LOWER = "abcdefghijklmnopqrstuvwxyz"
ALNUM = LOWER + "0123456789"
IDENT_TAIL = ALNUM + "_-"
HOST_TAIL = ALNUM + "._-"

SAMPLE_CATEGORIES = (
    "app-admin",
    "app-editors",
    "app-i18n",
    "app-misc",
    "app-shells",
    "dev-python",
    "dev-util",
    "games-action",
    "gui-wm",
    "media-libs",
    "media-video",
    "net-misc",
    "sys-apps",
    "sys-power",
)

SAMPLE_USE_BASES = (
    "X",
    "alsa",
    "archive",
    "bluetooth",
    "bwrap",
    "cjk",
    "dbus",
    "dvd",
    "egl",
    "ffmpeg",
    "gtk",
    "handbook",
    "icu",
    "pipewire",
    "qt6",
    "ssl",
    "vaapi",
    "vulkan",
    "wayland",
)

SAMPLE_USE_EXPAND_PREFIXES = ("video_cards", "cpu_flags_x86", "input_devices", "l10n")
SAMPLE_OVERLAYS = ("locez", "guru", "steam-overlay", "custom", "custom2", "myov", "hgov")
SAMPLE_ARCHES = ("amd64", "arm64")
SAMPLE_TIERS = ("core", "desktop", "extra")
SAMPLE_SYNC_TYPES = ("git", "mercurial", "rsync", "svn")
SAMPLE_SHELLS = ("fish", "zsh", "bash")

HOOK_TRIGGER_PATHS = (
    "systemd/system/demo.service.d/10-locezos.conf",
    "systemd/system.conf.d/90-locezos.conf",
    "sysctl.conf",
    "sysctl.d/90-locezos-tuning.conf",
    "udev/rules.d/99-demo.rules",
    "locale.gen",
    "ssh/sshd_config",
    "ssh/sshd_config.d/90-locezos-hardening.conf",
    "nftables.conf",
    "nftables.d/10-extra.nft",
    "fail2ban/jail.d/10-sshd.local",
    "systemd/journald.conf.d/90-locezos.conf",
    "fonts/local.conf",
    "motd",
    "locezos/starship.toml",
    "gnupg/pinentry-auto",
)

X86_PROC_FLAGS = (
    "mmx", "sse", "sse2", "pni", "ssse3", "sse4_1", "sse4_2", "aes",
    "avx", "avx2", "fma", "bmi1", "bmi2", "f16c", "movbe", "xsave",
    "abm", "lzcnt", "popcnt", "pclmulqdq", "sha_ni", "hypervisor",
)
ARM_PROC_FLAGS = ("fp", "asimd", "aes", "crc32", "sha1", "sha2", "neon", "vfp", "vfpv4")
PCI_GPU_VENDORS = ("0x1002", "0x8086", "0x10de", "0x1af4", "0x15ad", "0x1b36", "0x1234", "0x9999")
PCI_CLASSES = ("0x030000", "0x030200", "0x020000", "0x010802")

CJK_CHARS = "你好世界樱花系统配置テスト한글"
TUI_ALPHABET = ALNUM + " ._-/:()[]✦✿·" + CJK_CHARS + "\n\r\t"


# ---------------------------------------------------------------------------
# 1. Identifiers, Host Names & Repo Names
# ---------------------------------------------------------------------------

def st_ident(min_len: int = 2, max_len: int = 10) -> Strategy[str]:
    return tuples(
        sampled_from(LOWER),
        text(IDENT_TAIL, min_size=max(0, min_len - 1), max_size=max(0, max_len - 1)),
    ).map(lambda p: p[0] + p[1])


def st_host_name(*, valid: bool = True) -> Strategy[str]:
    if valid:
        return tuples(
            sampled_from(ALNUM),
            text(HOST_TAIL, min_size=1, max_size=14),
        ).map(lambda p: p[0] + p[1]).filter(lambda s: s != "common").with_edges("box", "vps-01", "my.host_2")
    return one_of(
        just("common"),
        just(""),
        just("."),
        just(".."),
        just("../escape"),
        just("host/sub"),
        just("-leading-dash"),
        just("has space"),
        st_ident().map(lambda s: f"{s}\n"),
        just("a" * 65),
    )


def st_repo_name(*, valid: bool = True) -> Strategy[str]:
    if valid:
        return tuples(
            sampled_from(ALNUM),
            text(IDENT_TAIL, min_size=1, max_size=14),
        ).map(lambda p: p[0] + p[1]).filter(
            lambda s: s not in ("DEFAULT", "gentoo", "locezos")
        ).with_edges("my-blooms", "guru", "custom_repo")
    return one_of(
        just("DEFAULT"),
        just("gentoo"),
        just("locezos"),
        just(""),
        just("../evil"),
        just("repo.with.dot"),
        just("-bad"),
        st_ident().map(lambda s: f"{s}\n"),
    )


def st_cmd_alias() -> Strategy[str]:
    return tuples(
        sampled_from(LOWER),
        text(IDENT_TAIL, min_size=1, max_size=10),
    ).map(lambda p: p[0] + p[1]).with_edges("locezos", "myos", "my-os_2")


# ---------------------------------------------------------------------------
# 2. Portage Atoms, USE Flags, IUSE & metadata.xml
# ---------------------------------------------------------------------------

def st_category() -> Strategy[str]:
    return sampled_from(SAMPLE_CATEGORIES)


def st_pkg_name() -> Strategy[str]:
    return tuples(
        sampled_from(LOWER),
        text(LOWER + "0123456789-", min_size=1, max_size=10),
    ).map(lambda p: (p[0] + p[1]).rstrip("-") or p[0]).filter(lambda s: "--" not in s)


def st_portage_atom(
    *,
    allow_version: bool = False,
    allow_slot: bool = False,
    allow_overlay: bool = False,
    allow_neg: bool = False,
) -> Strategy[str]:
    base = tuples(st_category(), st_pkg_name()).map(lambda cp: f"{cp[0]}/{cp[1]}")

    def _decorate(atom: str) -> Strategy[str]:
        parts: list[Strategy[str]] = [just(atom)]
        if allow_version:
            parts.append(
                tuples(sampled_from((">=", "<=", "=", "~")), integers(1, 9), integers(0, 20)).map(
                    lambda v: f"{v[0]}{atom}-{v[1]}.{v[2]}"
                )
            )
        if allow_slot:
            parts.append(integers(0, 6).map(lambda sl: f"{atom}:{sl}"))
        if allow_overlay:
            parts.append(sampled_from((*SAMPLE_OVERLAYS, "gentoo")).map(lambda ov: f"{atom}::{ov}"))
        if allow_neg:
            parts.append(just(f"-{atom}"))
        return one_of(*parts)

    return base.flatmap(_decorate).with_edges("app-misc/mc", "media-video/mpv", "gui-wm/gamescope")


def st_sibling_atom_pair() -> Strategy[tuple[str, str]]:
    """Generate `(cat/foo, cat/foo-suffix)` pairs to test exact-atom vs prefix-collision rules (B41)."""
    return tuples(
        st_category(),
        st_pkg_name(),
        sampled_from(("lua", "extra", "bin", "plugins", "common")),
    ).map(lambda t: (f"{t[0]}/{t[1]}", f"{t[0]}/{t[1]}-{t[2]}"))


def st_adversarial_atom() -> Strategy[str]:
    return one_of(
        just("*/*"),
        just("*/*::locez"),
        just("-app-misc/mc"),
        just("no-slash"),
        just(""),
        just("app-misc/bad name"),
        st_portage_atom().map(lambda a: f"{a}\n"),
    )


def st_use_flag(*, allow_neg: bool = True) -> Strategy[str]:
    base = sampled_from(SAMPLE_USE_BASES)
    if not allow_neg:
        return base
    return tuples(booleans(), base).map(lambda p: f"-{p[1]}" if p[0] else p[1])


def st_use_flag_list(*, min_size: int = 1, max_size: int = 6, allow_opposing: bool = True) -> Strategy[list[str]]:
    if allow_opposing:
        return lists(st_use_flag(allow_neg=True), min_size=min_size, max_size=max_size)
    return lists(st_use_flag(allow_neg=True), min_size=min_size, max_size=max_size, unique_by=lambda f: f.lstrip("-"))


def st_adversarial_use_flag() -> Strategy[str]:
    return one_of(
        just("VIDEO_CARDS:"),
        just("CPU_FLAGS_X86:"),
        just("foo:bar"),
        just(""),
        just("--bad"),
        just("bad flag"),
    )


def st_metadata_xml_case() -> Strategy[tuple[str, dict[str, str]]]:
    """Return `(xml_text, expected_flag_desc_map)` including nested `<pkg>` / `<flag>` inline tags (B79)."""
    flag_row = tuples(
        sampled_from(SAMPLE_USE_BASES),
        sampled_from(("Enable", "Support", "Build with")),
        optional(st_portage_atom()),
        sampled_from(("backend", "acceleration", "integration")),
    )

    def _render(rows: list[tuple[str, str, str | None, str]]) -> tuple[str, dict[str, str]]:
        lines = ["<pkgmetadata><use>"]
        expected: dict[str, str] = {}
        for name, verb, pkg, noun in rows:
            if pkg:
                lines.append(f"  <flag name='{name}'>{verb} <pkg>{pkg}</pkg>   {noun}</flag>")
                expected[name] = f"{verb} {pkg} {noun}"
            else:
                lines.append(f"  <flag name='{name}'>{verb} {noun}</flag>")
                expected[name] = f"{verb} {noun}"
        lines.append("</use></pkgmetadata>")
        return "\n".join(lines), expected

    return lists(flag_row, min_size=0, max_size=6, unique_by=lambda r: r[0]).map(_render)


def st_iuse_tokens() -> Strategy[list[str]]:
    """Generate Portage IUSE token lists mixing `+flag`, `-flag`, plain flags, and USE_EXPAND tokens (B80)."""
    feature = tuples(sampled_from(("", "+", "-")), sampled_from(SAMPLE_USE_BASES)).map(lambda p: p[0] + p[1])
    expand = tuples(
        sampled_from(("", "+")),
        sampled_from(SAMPLE_USE_EXPAND_PREFIXES),
        sampled_from(("amdgpu", "intel", "avx2", "en")),
    ).map(lambda t: f"{t[0]}{t[1]}_{t[2]}")
    return lists(one_of(feature, expand), min_size=1, max_size=10)


# ---------------------------------------------------------------------------
# 3. Ports, `host.toml` & `garden.toml`
# ---------------------------------------------------------------------------

def st_valid_port() -> Strategy[int]:
    return integers(1, 65535).with_edges(1, 22, 80, 443, 2222, 65535)


def st_valid_port_spec() -> Strategy[str]:
    single = st_valid_port().map(str)
    port_range = tuples(integers(1, 65000), integers(0, 500)).map(lambda p: f"{p[0]}-{min(65535, p[0] + p[1])}")
    return one_of(single, port_range).with_edges("22", "443", "61001-61999", "1-65535")


def st_invalid_port_spec() -> Strategy[str]:
    return one_of(
        just("0"),
        just("65536"),
        just("-22"),
        just("443-80"),
        just("0-100"),
        just("100-65536"),
        just("80-"),
        just("-80"),
        just("abc"),
        just(""),
        just("80-90-100"),
        just("٢٢"),        # non-ASCII Arabic-Indic digits (CE-12)
        just("²²"),        # Unicode superscript digits (CE-12)
        just("22\n"),
    )


def st_host_network_cfg() -> Strategy[dict[str, Any]]:
    return fixed_dicts({
        "ssh_port": st_valid_port(),
        "open_tcp_ports": lists(st_valid_port_spec(), min_size=0, max_size=4, unique_by=lambda x: x),
        "open_udp_ports": lists(st_valid_port_spec(), min_size=0, max_size=4, unique_by=lambda x: x),
        "forward_policy": sampled_from(("drop", "accept")),
        "explicit_fwd": booleans(),
    })


def st_invalid_toml_text() -> Strategy[str]:
    return sampled_from((
        "[network\nssh_port = 22\n",
        "[network]\nssh_port = \n",
        "[network]\nssh_port = 'unterminated\n",
        "===\n",
        "[a]\nk = 1\nk = 2\n",
    ))


def st_garden_toml_host_entry(*, valid: bool = True) -> Strategy[dict[str, Any]]:
    if valid:
        return fixed_dicts({
            "ssh": st_ident().map(lambda h: f"root@{h}.example.com"),
            "port": st_valid_port(),
            "alias": st_cmd_alias(),
            "local": booleans(),
        })
    return one_of(
        just({"port": True}),              # bool-is-int trap (B83)
        just({"port": False}),
        just({"port": 0}),
        just({"port": 65536}),
        just({"unknown_key": "oops"}),     # schema typo (B84)
    )


# ---------------------------------------------------------------------------
# 4. Profile Files, Mixin Graphs & Overlay XML
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MixinDef:
    name: str
    tier: str = "core"
    arches: tuple[str, ...] = ("amd64", "arm64")
    overlays: tuple[str, ...] = ()
    open_tcp: tuple[str, ...] = ()
    open_udp: tuple[str, ...] = ()
    forward_policy: str | None = None
    parents: tuple[str, ...] = ()
    packages: tuple[str, ...] = ()
    package_use: tuple[str, ...] = ()
    package_keywords: tuple[str, ...] = ()
    services: tuple[str, ...] = ()
    user_services: tuple[str, ...] = ()
    etc_files: dict[str, tuple[str, int]] = field(default_factory=dict)


@dataclass(frozen=True)
class RepoGraphSpec:
    split_garden: bool
    garden_repo_name: str
    upstream_mixins: tuple[MixinDef, ...]
    garden_mixins: tuple[MixinDef, ...]
    host_name: str
    host_arch: str
    host_parents: tuple[str, ...]
    host_packages: tuple[str, ...] = ()
    host_services: tuple[str, ...] = ()
    host_user_services: tuple[str, ...] = ()


def st_make_defaults_text(*, valid: bool = True) -> Strategy[str]:
    if valid:
        single = tuples(sampled_from(("USE", "VIDEO_CARDS", "CPU_FLAGS_X86", "L10N")), sampled_from(("-handbook", "-* intel", "aes avx2", "en zh-CN"))).map(
            lambda kv: f'{kv[0]}="{kv[1]}"'
        )
        multiline = just('USE="\n    -handbook\n    wayland\n"')
        return lists(one_of(single, multiline, just("# comment")), min_size=1, max_size=4).map(lambda ls: "\n".join(ls) + "\n")
    return one_of(
        just('*/* CPU_FLAGS_X86="aes"\n'),
        just("not_an_assignment\n"),
        just("123BAD=foo\n"),
    )


def st_mixin_graph(*, allow_cycles: bool = False, split_garden: bool | None = None) -> Strategy[RepoGraphSpec]:
    """Generate realistic upstream (+ optional split garden) mixin graphs & host specs."""
    split_s = booleans() if split_garden is None else just(split_garden)
    pool = ("base", "tools", "dev", "hardening", "containers", "tsshd", "gaming")

    def _build(cfg: tuple[bool, str, str, str, list[str], bool]) -> Strategy[RepoGraphSpec]:
        is_split, gname, hname, harch, mnames, inject_cycle = cfg
        up_prefix = "locezos:mixins/" if is_split else "../../mixins/"

        def _make_mixin(idx: int, name: str) -> Strategy[MixinDef]:
            prior = mnames[:idx]
            parent_cands = [f"../../mixins/{p}" for p in prior]
            if inject_cycle and len(mnames) >= 2:
                nxt = mnames[(idx + 1) % len(mnames)]
                parent_cands.append(f"../../mixins/{nxt}")
            return fixed_dicts({
                "arches": just(("amd64",)) if name == "gaming" else just(("amd64", "arm64")),
                "packages": lists(st_portage_atom(), min_size=0, max_size=3, unique_by=lambda x: x).map(lambda xs: tuple(sorted(xs))),
                "services": lists(st_systemd_unit(allow_disable=True), min_size=0, max_size=2, unique_by=lambda s: s.lstrip("-")).map(tuple),
                "user_services": lists(st_systemd_unit(allow_disable=True), min_size=0, max_size=1).map(tuple),
                "parents": (
                    lists(sampled_from(parent_cands), min_size=0, max_size=min(2, len(parent_cands)), unique_by=lambda x: x).map(tuple)
                    if parent_cands
                    else just(())
                ),
            }).map(
                lambda d: MixinDef(
                    name=name,
                    tier="extra" if name in ("tsshd", "gaming") else "core",
                    arches=d["arches"],
                    overlays=("locez",) if name == "tsshd" else (("steam-overlay", "locez") if name == "gaming" else ()),
                    open_udp=("61001-61999",) if name == "tsshd" else (),
                    forward_policy="accept" if name == "containers" else None,
                    parents=d["parents"],
                    packages=d["packages"],
                    services=d["services"],
                    user_services=d["user_services"],
                )
            )

        up_strats = tuples(*(_make_mixin(i, n) for i, n in enumerate(mnames)))
        return up_strats.map(
            lambda ups: RepoGraphSpec(
                split_garden=is_split,
                garden_repo_name=gname if is_split else "locezos",
                upstream_mixins=ups,
                garden_mixins=(),
                host_name=hname,
                host_arch=harch,
                host_parents=(
                    f"gentoo:default/linux/{harch}/23.0/systemd",
                    *(f"{up_prefix}{m.name}" for m in ups if harch in m.arches),
                ),
            )
        )

    return tuples(
        split_s,
        st_repo_name(valid=True),
        st_host_name(valid=True),
        sampled_from(SAMPLE_ARCHES),
        lists(sampled_from(pool), min_size=2, max_size=5, unique_by=lambda x: x),
        booleans() if allow_cycles else just(False),
    ).flatmap(_build)


def materialize_repo_graph(spec: RepoGraphSpec, base: Path) -> Context:
    """Materialize a `RepoGraphSpec` into temporary directories and return a ready `Context`."""
    fw = base / "locezos"
    (fw / "profiles").mkdir(parents=True, exist_ok=True)
    (fw / "profiles" / "repo_name").write_text("locezos\n", encoding="utf-8")
    (fw / "profiles" / "profiles.desc").write_text("# arch profile status\n", encoding="utf-8")
    (fw / "hosts" / "common" / "etc").mkdir(parents=True, exist_ok=True)

    toml_blocks: list[str] = []
    for m in spec.upstream_mixins:
        mdir = fw / "profiles" / "mixins" / m.name
        mdir.mkdir(parents=True, exist_ok=True)
        if m.parents:
            (mdir / "parent").write_text("\n".join(m.parents) + "\n", encoding="utf-8")
        if m.packages:
            (mdir / "packages").write_text("\n".join(m.packages) + "\n", encoding="utf-8")
        if m.package_use:
            (mdir / "package.use").write_text("\n".join(m.package_use) + "\n", encoding="utf-8")
        if m.package_keywords:
            (mdir / "package.accept_keywords").write_text("# Generated\n" + "\n".join(m.package_keywords) + "\n", encoding="utf-8")
        if m.services:
            (mdir / "services").write_text("\n".join(m.services) + "\n", encoding="utf-8")
        if m.user_services:
            (mdir / "user-services").write_text("\n".join(m.user_services) + "\n", encoding="utf-8")
        for rel, (content, mode) in m.etc_files.items():
            p = mdir / "etc" / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            p.chmod(mode)

        lines = [
            f"[{m.name}]",
            f'tier = "{m.tier}"',
            f"arches = [{', '.join(repr(a) for a in m.arches)}]",
            f"overlays = [{', '.join(repr(o) for o in m.overlays)}]",
            f'summary = "Mixin {m.name}"',
        ]
        if m.open_tcp:
            lines.append(f"open_tcp = [{', '.join(repr(p) for p in m.open_tcp)}]")
        if m.open_udp:
            lines.append(f"open_udp = [{', '.join(repr(p) for p in m.open_udp)}]")
        if m.forward_policy:
            lines.append(f'forward_policy = "{m.forward_policy}"')
        toml_blocks.append("\n".join(lines))

    (fw / "profiles" / "mixins.toml").write_text("\n\n".join(toml_blocks) + "\n", encoding="utf-8")

    if spec.split_garden:
        garden = base / spec.garden_repo_name
        (garden / "profiles").mkdir(parents=True, exist_ok=True)
        (garden / "profiles" / "repo_name").write_text(f"{spec.garden_repo_name}\n", encoding="utf-8")
        (garden / "hosts" / "common" / "etc").mkdir(parents=True, exist_ok=True)
    else:
        garden = fw

    prof_dir = garden / "profiles" / "hosts" / spec.host_name
    host_dir = garden / "hosts" / spec.host_name
    prof_dir.mkdir(parents=True, exist_ok=True)
    host_dir.mkdir(parents=True, exist_ok=True)
    (prof_dir / "parent").write_text("\n".join(spec.host_parents) + "\n", encoding="utf-8")
    if spec.host_packages:
        (prof_dir / "packages").write_text("\n".join(spec.host_packages) + "\n", encoding="utf-8")
    if spec.host_services:
        (host_dir / "services").write_text("\n".join(spec.host_services) + "\n", encoding="utf-8")
    if spec.host_user_services:
        (host_dir / "user-services").write_text("\n".join(spec.host_user_services) + "\n", encoding="utf-8")
    (garden / "profiles" / "profiles.desc").write_text(f"{spec.host_arch} hosts/{spec.host_name} stable\n", encoding="utf-8")

    return Context(fw, garden)


def st_repositories_xml() -> Strategy[tuple[str, dict[str, tuple[str, str]]]]:
    """Generate Gentoo `repositories.xml` with permuted `<source>` types + expected best source (B45)."""
    prio = {"git": 0, "mercurial": 1, "rsync": 2, "svn": 3}

    repo_strat = tuples(
        st_repo_name(valid=True),
        lists(sampled_from((*SAMPLE_SYNC_TYPES, "tar")), min_size=1, max_size=4, unique_by=lambda x: x),
    )

    def _render(repos: list[tuple[str, list[str]]]) -> tuple[str, dict[str, tuple[str, str]]]:
        chunks = ["<repositories>"]
        expected: dict[str, tuple[str, str]] = {}
        for name, stypes in repos:
            chunks.append(f"<repo><name>{name}</name><description>Desc {name}</description>")
            sources: list[tuple[str, str]] = []
            for st in stypes:
                uri = f"https://example.org/{st}/{name}"
                chunks.append(f'<source type="{st}">{uri}</source>')
                sources.append((st, uri))
            chunks.append("</repo>")
            best = min(sources, key=lambda pair: (prio.get(pair[0], 99), sources.index(pair)))
            expected[name] = best
        chunks.append("</repositories>")
        return "".join(chunks), expected

    return lists(repo_strat, min_size=1, max_size=6, unique_by=lambda r: r[0]).map(_render)


# ---------------------------------------------------------------------------
# 5. `/etc` Trees, Ownership Manifests & Systemd
# ---------------------------------------------------------------------------

def st_etc_rel_path() -> Strategy[Path]:
    return sampled_from(HOOK_TRIGGER_PATHS).map(Path)


def st_etc_mode() -> Strategy[int]:
    return sampled_from((0o644, 0o755, 0o600, 0o440))


def st_etc_layer_files() -> Strategy[dict[str, tuple[str, int]]]:
    """Generate `{rel_path: (content, mode)}` mappings for `/etc` layer merge tests."""
    return dicts(
        sampled_from(("a.conf", "b.conf", "sub/c.conf", "gnupg/pinentry-auto", "sysctl.d/90-test.conf")),
        tuples(text(ALNUM + " =\n#", min_size=1, max_size=24), st_etc_mode()),
        min_size=0,
        max_size=5,
    )


def st_systemd_unit(*, allow_bare: bool = False, allow_disable: bool = False) -> Strategy[str]:
    base = sampled_from(("sshd", "docker", "fail2ban", "nftables-load", "bluetooth", "sddm", "fstrim", "gpg-agent"))
    sfx = sampled_from((".service", ".socket", ".timer"))
    unit_s = (
        one_of(base, tuples(base, sfx).map(lambda p: p[0] + p[1]))
        if allow_bare
        else tuples(base, sfx).map(lambda p: p[0] + p[1])
    )
    if not allow_disable:
        return unit_s
    return tuples(booleans(), unit_s).map(lambda p: f"-{p[1]}" if p[0] else p[1])


def st_systemctl_show_case() -> Strategy[tuple[list[str], str, dict[str, tuple[str, bool, bool]]]]:
    """Generate `(units, raw_show_stdout, expected_parsed_map)` including failed/not-found/truncated (B30, B39)."""
    row_strat = tuples(
        st_systemd_unit(),
        sampled_from(("loaded", "not-found", "masked")),
        sampled_from(("enabled", "enabled-runtime", "disabled", "static", "")),
        sampled_from(("active", "inactive", "failed", "activating")),
    )

    def _build(pair: tuple[list[tuple[str, str, str, str]], bool]) -> tuple[list[str], str, dict[str, tuple[str, bool, bool]]]:
        rows, truncate_last = pair
        units = [r[0] for r in rows]
        emitted = rows[:-1] if (truncate_last and len(rows) > 1) else rows
        blocks: list[str] = []
        expected: dict[str, tuple[str, bool, bool]] = {}
        for u, ls, ufs, act in emitted:
            blocks.append(f"LoadState={ls}\nActiveState={act}\nUnitFileState={ufs}")
            state = "not-found" if (ls == "not-found" or not ufs) else ufs
            expected[u] = (state, act == "active", act == "failed")
        for u in units:
            expected.setdefault(u, ("not-found", False, False))
        return units, "\n\n".join(blocks) + ("\n" if blocks else ""), expected

    return tuples(
        lists(row_strat, min_size=1, max_size=6, unique_by=lambda r: r[0]),
        booleans(),
    ).map(_build)


# ---------------------------------------------------------------------------
# 6. Hardware Probes & `hardware.toml`
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class HardwareFsSpec:
    arch: str
    cpu_vendor: str
    cpu_flags: tuple[str, ...]
    ram_kib: int
    gpus: tuple[tuple[str, str], ...]  # (pci_class, pci_vendor)
    has_battery: bool
    has_bluetooth: bool
    has_wifi: bool
    is_efi: bool


def st_cpuid2cpuflags_output() -> Strategy[str]:
    valid_prefixed = lists(sampled_from(("aes", "avx", "avx2", "fma3", "sse4_2")), min_size=1, max_size=5, unique_by=lambda x: x).map(
        lambda fs: f"*/* CPU_FLAGS_X86: {' '.join(fs)}\n"
    )
    valid_plain = lists(sampled_from(("aes", "crc32", "neon", "sha1")), min_size=1, max_size=4, unique_by=lambda x: x).map(
        lambda fs: f"CPU_FLAGS_ARM: {' '.join(fs)}\n"
    )
    return one_of(valid_prefixed, valid_plain, just(""), just("invalid line\n"), just("OTHER_VAR: foo\n"), just("CPU_FLAGS_X86:\n"))


def st_hardware_fs_spec() -> Strategy[HardwareFsSpec]:
    def _for_arch(arch: str) -> Strategy[HardwareFsSpec]:
        flag_pool = X86_PROC_FLAGS if arch == "amd64" else ARM_PROC_FLAGS
        vendor_s = sampled_from(("GenuineIntel", "AuthenticAMD")) if arch == "amd64" else just("ARM")
        return builds(
            HardwareFsSpec,
            arch=just(arch),
            cpu_vendor=vendor_s,
            cpu_flags=lists(sampled_from(flag_pool), min_size=0, max_size=16, unique_by=lambda x: x).map(tuple),
            ram_kib=one_of(just(0), integers(512 * 1024, 64 * 1024 * 1024)),
            gpus=lists(tuples(sampled_from(PCI_CLASSES), sampled_from(PCI_GPU_VENDORS)), min_size=0, max_size=3).map(tuple),
            has_battery=booleans(),
            has_bluetooth=booleans(),
            has_wifi=booleans(),
            is_efi=booleans(),
        )

    return sampled_from(SAMPLE_ARCHES).flatmap(_for_arch)


def materialize_hw_fs(spec: HardwareFsSpec, root: Path) -> tuple[Path, Path]:
    """Create synthetic `/proc` & `/sys` trees from a `HardwareFsSpec`."""
    proc = root / "proc"
    sysfs = root / "sys"
    proc.mkdir(parents=True, exist_ok=True)
    sysfs.mkdir(parents=True, exist_ok=True)

    if spec.arch == "amd64":
        cpu_txt = f"vendor_id\t: {spec.cpu_vendor}\nflags\t\t: {' '.join(spec.cpu_flags)}\n"
    else:
        cpu_txt = f"Features\t: {' '.join(spec.cpu_flags)}\n"
    (proc / "cpuinfo").write_text(cpu_txt, encoding="utf-8")
    if spec.ram_kib > 0:
        (proc / "meminfo").write_text(f"MemTotal:       {spec.ram_kib} kB\n", encoding="utf-8")

    for i, (cls, ven) in enumerate(spec.gpus):
        dev = sysfs / "bus" / "pci" / "devices" / f"0000:00:{i:02x}.0"
        dev.mkdir(parents=True, exist_ok=True)
        (dev / "class").write_text(f"{cls}\n", encoding="utf-8")
        (dev / "vendor").write_text(f"{ven}\n", encoding="utf-8")

    if spec.has_battery:
        bat = sysfs / "class" / "power_supply" / "BAT0"
        bat.mkdir(parents=True, exist_ok=True)
        (bat / "type").write_text("Battery\n", encoding="utf-8")
    if spec.has_bluetooth:
        (sysfs / "class" / "bluetooth" / "hci0").mkdir(parents=True, exist_ok=True)
    if spec.has_wifi:
        (sysfs / "class" / "net" / "wlan0" / "wireless").mkdir(parents=True, exist_ok=True)
    if spec.is_efi:
        (sysfs / "firmware" / "efi").mkdir(parents=True, exist_ok=True)
    return proc, sysfs


def st_hardware_predicate(*, valid: bool = True) -> Strategy[str]:
    if not valid:
        return sampled_from(("unknown_pred", "ram_le:abc", "ram_ge:", "arch:", "not:bogus", ""))
    simple = sampled_from(("bare_metal", "vm", "container", "has_battery", "has_bluetooth", "has_wifi", "is_efi", "preset_mode"))
    prefixed = one_of(
        sampled_from(SAMPLE_ARCHES).map(lambda a: f"arch:{a}"),
        sampled_from(("GenuineIntel", "AuthenticAMD")).map(lambda c: f"cpu:{c}"),
        sampled_from(("amd", "intel", "nvidia")).map(lambda g: f"gpu:{g}"),
        just("any_gpu:amd,intel,nvidia"),
        sampled_from(("binpkg", "desktop-plasma", "zram")).map(lambda m: f"mixin:{m}"),
        floats(1.0, 32.0).map(lambda r: f"ram_le:{r}"),
        floats(1.0, 32.0).map(lambda r: f"ram_ge:{r}"),
    )
    atom = one_of(simple, prefixed)
    maybe_neg = tuples(booleans(), atom).map(lambda p: f"not:{p[1]}" if p[0] else p[1])
    return lists(maybe_neg, min_size=1, max_size=2).map(lambda xs: "|".join(xs))


# ---------------------------------------------------------------------------
# 7. CLI Completions, `mix use` Argv & Unicode TUI Text
# ---------------------------------------------------------------------------

def st_mix_use_argv() -> Strategy[tuple[list[str], str, list[str]]]:
    """Generate `(argv, atom, expected_flags)` for `parse_cli_args` negative USE flag tests (B46)."""
    opt_subset = lists(sampled_from(("-a", "--apply", "-y", "--yes")), min_size=0, max_size=2, unique_by=lambda x: x)

    def _build(t: tuple[str, list[str], list[str], bool]) -> tuple[list[str], str, list[str]]:
        atom, flags, opts, opts_after = t
        if opts_after:
            argv = ["mix", "use", atom, *flags, *opts]
        else:
            argv = ["mix", "use", *opts, atom, *flags]
        return argv, atom, flags

    return tuples(
        st_portage_atom(),
        st_use_flag_list(min_size=1, max_size=5),
        opt_subset,
        booleans(),
    ).map(_build)


def st_completion_items() -> Strategy[list[tuple[str, str]]]:
    val = one_of(st_ident(), st_portage_atom(allow_overlay=True), just("__file__"))
    desc = text(ALNUM + " :-()\t\n" + CJK_CHARS[:4], min_size=0, max_size=20)
    return lists(tuples(val, desc), min_size=0, max_size=8, unique_by=lambda p: p[0])


def st_unicode_tui_text() -> Strategy[str]:
    return text(TUI_ALPHABET, min_size=0, max_size=32).with_edges("", "你好世界", "abc\tdef\nghi", "✿ LocezOS · 中文测试")


# ---------------------------------------------------------------------------
# 8. Deploy SSH Targets & Git Porcelain v2
# ---------------------------------------------------------------------------

def st_ssh_target() -> Strategy[tuple[str | None, str, str]]:
    """Return `(expected_user_or_None, expected_host, target_str)` (B21)."""
    host = tuples(st_ident(), sampled_from(("", ".example.com", ".locez.me"))).map(lambda p: p[0] + p[1])
    return tuples(optional(st_ident()), host).map(
        lambda uh: (uh[0], uh[1], f"{uh[0]}@{uh[1]}" if uh[0] is not None else uh[1])
    )


def st_ssh_opts_case() -> Strategy[tuple[int, bool, bool, bool]]:
    return tuples(st_valid_port(), booleans(), booleans(), booleans())


def st_git_porcelain_v2() -> Strategy[tuple[str, int, int, int]]:
    """Return `(porcelain_v2_stdout, expected_dirty, expected_ahead, expected_behind)`."""
    def _build(t: tuple[int, int, int, int]) -> tuple[str, int, int, int]:
        ahead, behind, modified, untracked = t
        lines = [
            "# branch.oid 0123456789abcdef",
            "# branch.head main",
            f"# branch.ab +{ahead} -{behind}",
        ]
        for i in range(modified):
            lines.append(f"1 .M N... 100644 100644 100644 deadbeef deadbeef file_{i}.py")
        for i in range(untracked):
            lines.append(f"? untracked_{i}.txt")
        return "\n".join(lines) + "\n", modified + untracked, ahead, behind

    return tuples(integers(0, 20), integers(0, 20), integers(0, 10), integers(0, 10)).map(_build)


__all__ = [
    "HardwareFsSpec",
    "MixinDef",
    "RepoGraphSpec",
    "materialize_hw_fs",
    "materialize_repo_graph",
    "st_adversarial_atom",
    "st_adversarial_use_flag",
    "st_category",
    "st_cmd_alias",
    "st_completion_items",
    "st_cpuid2cpuflags_output",
    "st_etc_layer_files",
    "st_etc_mode",
    "st_etc_rel_path",
    "st_garden_toml_host_entry",
    "st_git_porcelain_v2",
    "st_hardware_fs_spec",
    "st_hardware_predicate",
    "st_host_name",
    "st_host_network_cfg",
    "st_ident",
    "st_invalid_port_spec",
    "st_invalid_toml_text",
    "st_iuse_tokens",
    "st_make_defaults_text",
    "st_metadata_xml_case",
    "st_mix_use_argv",
    "st_mixin_graph",
    "st_pkg_name",
    "st_portage_atom",
    "st_repo_name",
    "st_repositories_xml",
    "st_sibling_atom_pair",
    "st_ssh_opts_case",
    "st_ssh_target",
    "st_systemctl_show_case",
    "st_systemd_unit",
    "st_unicode_tui_text",
    "st_use_flag",
    "st_use_flag_list",
    "st_valid_port",
    "st_valid_port_spec",
]
