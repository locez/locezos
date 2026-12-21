"""Host scaffolding (locezos init) and declarative VPS hardening templates."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import socket
from pathlib import Path

from . import config, system, ui


def render_motd(host: str, arch_label: str, preset: str) -> str:
    wish = (
        "May your kernels boot clean & builds stay green"
        if preset == "desktop"
        else "May your uptime stay long & deploys stay clean"
    )
    tagline = wish if config.PROG == "locezos" else f"Powered by LocezOS · {wish}"
    title = f"✿  Welcome to {config.BRAND} · {host} ({arch_label})  ✦"
    width = max(len(title) + 4, len(tagline) + 8, 55)
    bar = "─" * width
    return (
        f"╭{bar}╮\n"
        f"│  {title:<{width - 2}}│\n"
        f"│     {tagline:<{width - 5}}│\n"
        f"╰{bar}╯\n"
    )


def render_nftables_conf(ssh_port: int, *, containers: bool) -> str:
    fwd_policy = "accept" if containers else "drop"
    fwd_note = "  # allow container/k0s bridge forwarding" if containers else ""
    return (
        "#!/usr/bin/nft -f\n"
        "# Managed by LocezOS hardening — edit open TCP/UDP ports per host\n\n"
        "flush ruleset\n\n"
        "table inet filter {\n"
        "    chain input {\n"
        "        type filter hook input priority filter; policy drop;\n\n"
        "        # Loopback & established connections\n"
        '        iifname "lo" accept\n'
        "        ct state established,related accept\n"
        "        ct state invalid drop\n\n"
        "        # ICMP / ICMPv6 (ping, PMTU, NDP)\n"
        "        ip protocol icmp icmp type { echo-request, destination-unreachable, time-exceeded } accept\n"
        "        ip6 nexthdr ipv6-icmp accept\n\n"
        "        # Open inbound ports (customize per host)\n"
        f"        tcp dport {{ {ssh_port} }} accept\n"
        "        # tcp dport { 80, 443 } accept\n"
        "    }\n\n"
        "    chain forward {\n"
        f"        type filter hook forward priority filter; policy {fwd_policy};{fwd_note}\n"
        "    }\n\n"
        "    chain output {\n"
        "        type filter hook output priority filter; policy accept;\n"
        "    }\n"
        "}\n"
    )


def write_hardening_configs(host_dir: Path, ssh_port: int, *, containers: bool) -> None:
    etc_dir = host_dir / "etc"
    sshd_conf = etc_dir / "ssh" / "sshd_config.d" / "90-locezos-hardening.conf"
    sshd_conf.parent.mkdir(parents=True, exist_ok=True)
    sshd_lines = [
        "# Managed by LocezOS hardening",
        "PermitRootLogin prohibit-password",
        "PasswordAuthentication no",
        "KbdInteractiveAuthentication no",
    ]
    if ssh_port != 22:
        sshd_lines.append(f"Port {ssh_port}")
    sshd_conf.write_text("\n".join(sshd_lines) + "\n", encoding="utf-8")

    f2b_conf = etc_dir / "fail2ban" / "jail.d" / "10-sshd.local"
    f2b_conf.parent.mkdir(parents=True, exist_ok=True)
    f2b_conf.write_text(
        "[DEFAULT]\n"
        "banaction = nftables-multiport\n"
        "backend = systemd\n\n"
        "[sshd]\n"
        "enabled = true\n"
        f"port = {ssh_port}\n"
        "maxretry = 5\n"
        "findtime = 10m\n"
        "bantime = 1h\n",
        encoding="utf-8",
    )

    nft_conf = etc_dir / "nftables.conf"
    nft_conf.parent.mkdir(parents=True, exist_ok=True)
    nft_conf.write_text(render_nftables_conf(ssh_port, containers=containers), encoding="utf-8")

    nft_unit = etc_dir / "systemd" / "system" / "nftables-load.service.d" / "10-etc-conf.conf"
    nft_unit.parent.mkdir(parents=True, exist_ok=True)
    nft_unit.write_text(
        "[Service]\n"
        "ExecStart=\n"
        "ExecStart=/usr/bin/nft -f /etc/nftables.conf\n"
        "ExecReload=/usr/bin/nft -f /etc/nftables.conf\n",
        encoding="utf-8",
    )


def cmd_init(args: argparse.Namespace) -> None:
    name = args.name or args.host
    if name == "common" or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name):
        ui.die(f"invalid host name '{name}'")

    host_dir = config.FLEET_ROOT / "hosts" / name
    prof_dir = config.FLEET_ROOT / "profiles" / "hosts" / name
    if (host_dir.exists() or prof_dir.exists()) and not args.force:
        ui.die(f"host '{name}' already exists (pass --force to overwrite)")

    mixins_root = config.REPO_ROOT / "profiles" / "mixins"
    available_mixins = sorted(p.name for p in mixins_root.iterdir() if p.is_dir())
    if args.mixins:
        raw_mixins = [m.strip() for m in args.mixins.split(",") if m.strip()]
        unknown = [m for m in raw_mixins if m not in available_mixins]
        if unknown:
            ui.die(f"unknown mixin(s): {', '.join(unknown)} (available: {', '.join(available_mixins)})")
    else:
        raw_mixins = list(config.INIT_PRESETS[args.preset])

    mixins: list[str] = []
    for m in raw_mixins:
        if args.no_binpkg and m == "binpkg":
            continue
        if m not in mixins:
            mixins.append(m)

    use_binpkg = "binpkg" in mixins
    arch, is_native = system.detect_arch(args.arch)
    arch_label = "x86_64" if arch == "amd64" else "aarch64"

    if args.v3 and arch != "amd64":
        ui.die("--v3 only applies to amd64 hosts")
    if args.v3:
        use_v3 = True
    elif args.no_v3:
        use_v3 = False
    else:
        use_v3 = (arch == "amd64" and is_native and system.detect_x86_64_v3())

    binpkg_variant = "arm64" if arch == "arm64" else ("x86-64-v3" if use_v3 else "x86-64")
    if arch == "amd64" and "desktop-plasma" in mixins:
        base_profile = "gentoo:default/linux/amd64/23.0/desktop/plasma/systemd"
    else:
        base_profile = f"gentoo:default/linux/{arch}/23.0/systemd"

    if use_binpkg:
        common_flags = "-march=x86-64-v3 -O2 -pipe" if (arch == "amd64" and use_v3) else "-O2 -pipe"
    else:
        common_flags = "-march=native -O2 -pipe" if arch == "amd64" else "-mcpu=native -O2 -pipe"

    jobs = (os.cpu_count() or 2) if is_native else 2
    emerge_jobs = max(2, min(jobs, 4))
    binhost_base, gentoo_mirrors = config.BINHOST_MIRRORS[args.binhost]
    cpu_flags_line = system.detect_cpu_flags(is_native)

    ui.banner(f"✿ {config.BRAND} · Init ✦ host: {name} [{args.preset}]")
    prof_dir.mkdir(parents=True, exist_ok=True)
    host_dir.mkdir(parents=True, exist_ok=True)

    # 1. profiles/hosts/<name>/
    mixin_prefix = f"{config.REPO_DST.name}:mixins/" if config.is_split_fleet() else "../../mixins/"
    parent_lines = [base_profile, *[f"{mixin_prefix}{m}" for m in mixins]]
    (prof_dir / "parent").write_text("\n".join(parent_lines) + "\n", encoding="utf-8")

    md_lines = [f"# Hardware & host-specific defaults for {name} ({arch_label})"]
    if cpu_flags_line:
        md_lines.append(cpu_flags_line)
    else:
        var = "CPU_FLAGS_X86" if arch == "amd64" else "CPU_FLAGS_ARM"
        md_lines.append(f"# Run 'cpuid2cpuflags' on {name} to populate {var}")
    if "desktop-plasma" in mixins:
        md_lines.append('# VIDEO_CARDS="-* intel"  # Set your GPU drivers (amdgpu/radeonsi/nvidia/intel)')
    (prof_dir / "make.defaults").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    (prof_dir / "packages").write_text(
        f"# Host-only packages for {name} (prefix with '-' to exclude an inherited mixin package)\n",
        encoding="utf-8",
    )

    desc_path = config.FLEET_ROOT / "profiles" / "profiles.desc"
    desc_text = desc_path.read_text(encoding="utf-8") if desc_path.is_file() else ""
    if f"hosts/{name}" not in desc_text:
        sep = "" if (not desc_text or desc_text.endswith("\n")) else "\n"
        desc_path.write_text(f"{desc_text}{sep}{arch:<7} hosts/{name:<15} exp\n", encoding="utf-8")

    # 2. hosts/<name>/
    make_conf_lines = [
        f"# Compiler & Parallelism ({name} · {arch_label})",
        f'COMMON_FLAGS="{common_flags}"',
        'CFLAGS="${COMMON_FLAGS}"',
        'CXXFLAGS="${COMMON_FLAGS}"',
        'FCFLAGS="${COMMON_FLAGS}"',
        'FFLAGS="${COMMON_FLAGS}"',
        "",
        f'MAKEOPTS="-j{jobs} -l{jobs}"',
        f'EMERGE_DEFAULT_OPTS="--jobs {emerge_jobs} --load-average={jobs} --ask --verbose"',
        "",
        "# Mirrors & License",
        'ACCEPT_LICENSE="*"',
        f'GENTOO_MIRRORS="{gentoo_mirrors}"',
        "LC_MESSAGES=C.utf8",
    ]
    (host_dir / "make.conf").write_text("\n".join(make_conf_lines) + "\n", encoding="utf-8")

    binrepos_dir = host_dir / "binrepos.conf"
    if use_binpkg:
        binrepos_dir.mkdir(parents=True, exist_ok=True)
        (binrepos_dir / "gentoobinhost.conf").write_text(
            f"[gentoobinhost]\n"
            f"priority = 1\n"
            f"sync-uri = {binhost_base}/releases/{arch}/binpackages/23.0/{binpkg_variant}\n",
            encoding="utf-8",
        )
    elif binrepos_dir.is_dir():
        shutil.rmtree(binrepos_dir)

    kw_dir = host_dir / "package.accept_keywords"
    use_dir = host_dir / "package.use"
    kw_dir.mkdir(parents=True, exist_ok=True)
    use_dir.mkdir(parents=True, exist_ok=True)
    (kw_dir / "00-overlays").write_text(
        f"# Allow packages from the locez overlay\n*/*::locez ~{arch}\n",
        encoding="utf-8",
    )
    (kw_dir / "zz-autounmask").write_text("# Temporary emerge --autounmask-write inbox\n", encoding="utf-8")
    (use_dir / "zz-autounmask").write_text("# Temporary emerge --autounmask-write inbox\n", encoding="utf-8")

    svc_lines = [f"# Enabled systemd services for {name}", "sshd.service", "systemd-timesyncd.service"]
    if "hardening" in mixins:
        svc_lines.extend(["nftables-load.service", "fail2ban.service"])
        write_hardening_configs(host_dir, args.ssh_port, containers=("containers" in mixins))
    if "desktop-plasma" in mixins:
        svc_lines.extend(["NetworkManager.service", "sddm.service"])
    (host_dir / "services").write_text("\n".join(svc_lines) + "\n", encoding="utf-8")

    motd_path = host_dir / "etc" / "motd"
    motd_path.parent.mkdir(parents=True, exist_ok=True)
    motd_path.write_text(render_motd(name, arch_label, args.preset), encoding="utf-8")

    ui.ok(f"Created profile: {config.rel_display(prof_dir)} ({base_profile})")
    ui.ok(f"Selected mixins: {', '.join(mixins)}")
    ui.ok(f"Created host dir: {config.rel_display(host_dir)}")
    if use_binpkg:
        ui.ok(f"Enabled Gentoo binpkg: {binpkg_variant} ({args.binhost})")
    if "hardening" in mixins:
        ui.ok(f"Scaffolded VPS hardening: sshd (pubkey-only, port {args.ssh_port}) + nftables + fail2ban")
    print()
    flag = "" if name == socket.gethostname() else f" --host {name}"
    ui.info(f"Next: review {config.rel_display(host_dir)} & {config.rel_display(prof_dir)}, then run:")
    print(ui.paint("sakura", f"  {config.PROG}{flag} bloom && {config.PROG}{flag} weave --sync && {config.PROG}{flag} bloom services"))
