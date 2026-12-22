"""Garden & host scaffolding (locezos seed / locezos init) driven by external templates."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import socket
from pathlib import Path

from . import config, hardware, mixins as mixin_lib, system, ui
from .context import Context


def render_motd(ctx: Context, host: str, arch_label: str, preset: str) -> str:
    wish = (
        "May your kernels boot clean & builds stay green"
        if preset == "desktop"
        else "May your uptime stay long & deploys stay clean"
    )
    tagline = wish if ctx.prog == "locezos" else f"Powered by LocezOS · {wish}"
    title = f"✿  Welcome to {ctx.brand} · {host} ({arch_label})  ✦"
    width = max(len(title) + 4, len(tagline) + 8, 55)
    bar = "─" * width
    return (
        f"╭{bar}╮\n"
        f"│  {title:<{width - 2}}│\n"
        f"│     {tagline:<{width - 5}}│\n"
        f"╰{bar}╯\n"
    )


def render_nftables_conf(ssh_port: int, *, containers: bool, tsshd: bool = False) -> str:
    fwd_policy = "accept" if containers else "drop"
    fwd_note = "  # allow container/k0s bridge forwarding" if containers else ""
    udp_block = (
        "\n\n        # Weak-network UDP roaming (tsshd / trzsz-ssh)\n"
        "        udp dport 61001-61999 accept"
        if tsshd
        else ""
    )
    return system.render_template(
        "host/nftables.conf.tmpl",
        ssh_port=ssh_port,
        fwd_policy=fwd_policy,
        fwd_note=fwd_note,
        udp_block=udp_block,
    )


def write_hardening_overrides(host_dir: Path, ssh_port: int, *, containers: bool, tsshd: bool) -> None:
    """Write ONLY host-specific overrides over profiles/mixins/hardening/etc/ defaults."""
    etc_dir = host_dir / "etc"
    if ssh_port != 22:
        sshd_conf = etc_dir / "ssh" / "sshd_config.d" / "90-locezos-hardening.conf"
        sshd_conf.parent.mkdir(parents=True, exist_ok=True)
        sshd_conf.write_text(system.render_template("host/sshd-port.conf.tmpl", ssh_port=ssh_port), encoding="utf-8")

        f2b_conf = etc_dir / "fail2ban" / "jail.d" / "10-sshd.local"
        f2b_conf.parent.mkdir(parents=True, exist_ok=True)
        f2b_conf.write_text(system.render_template("host/fail2ban-sshd.local.tmpl", ssh_port=ssh_port), encoding="utf-8")

    if ssh_port != 22 or containers or tsshd:
        nft_conf = etc_dir / "nftables.conf"
        nft_conf.parent.mkdir(parents=True, exist_ok=True)
        nft_conf.write_text(
            render_nftables_conf(ssh_port, containers=containers, tsshd=tsshd),
            encoding="utf-8",
        )


def cmd_seed(ctx: Context, args: argparse.Namespace) -> None:
    dest = Path(args.path or f"~/{ctx.prog}-blooms").expanduser().resolve()
    if dest == ctx.framework_root.resolve():
        ui.die("cannot seed a garden repository inside the upstream LocezOS repository itself")

    repo_name = args.name or dest.name
    if repo_name in ("gentoo", ctx.repo_dst.name) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", repo_name):
        ui.die(f"invalid garden repo name '{repo_name}' (must be alphanumeric/dash/underscore and not 'gentoo' or '{ctx.repo_dst.name}')")

    if (dest / "profiles" / "repo_name").exists() and not args.force:
        ui.die(f"garden repository already exists at {dest} (pass --force to overwrite scaffold files)")

    ui.banner(f"✿ {ctx.brand} · Seed ✦ garden: {repo_name}")
    for sub in ("metadata", "profiles/mixins", "profiles/hosts", "hosts/common/repos.conf", "plugins"):
        (dest / sub).mkdir(parents=True, exist_ok=True)

    tmpl_vars = {
        "repo_name": repo_name,
        "upstream_repo": ctx.repo_dst.name,
        "prog": ctx.prog,
        "brand": ctx.brand,
    }
    (dest / "metadata" / "layout.conf").write_text(system.render_template("garden/layout.conf.tmpl", **tmpl_vars), encoding="utf-8")
    (dest / "profiles" / "repo_name").write_text(f"{repo_name}\n", encoding="utf-8")
    (dest / "profiles" / "profiles.desc").write_text(
        f"# Host profiles for {repo_name} (populated automatically by '{ctx.prog} init')\n",
        encoding="utf-8",
    )
    (dest / "profiles" / "mixins" / "README.md").write_text(
        system.render_template("garden/mixins-README.md.tmpl", **tmpl_vars),
        encoding="utf-8",
    )
    (dest / "hosts" / "common" / "repos.conf" / f"{repo_name}.conf").write_text(
        system.render_template("garden/repo.conf.tmpl", **tmpl_vars),
        encoding="utf-8",
    )
    (dest / ".gitignore").write_text("*.bak\n*~\n.*.swp\n", encoding="utf-8")
    (dest / "Makefile").write_text(system.render_template("garden/Makefile.tmpl", **tmpl_vars), encoding="utf-8")
    (dest / "README.md").write_text(system.render_template("garden/README.md.tmpl", **tmpl_vars), encoding="utf-8")

    if not (dest / ".git").exists() and shutil.which("git"):
        system.run(["git", "-C", str(dest), "init", "-b", "main"], capture=True)
        ui.ok(f"Initialized git repository at {dest}")

    if not args.no_link:
        cfg_path = config.GARDEN_CONFIG_PATHS[0]
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(f"{dest}\n", encoding="utf-8")
        ui.ok(f"Linked default garden ({cfg_path}) -> {dest}")

    ui.ok(f"Created Portage garden repo '{repo_name}' (masters = gentoo {ctx.repo_dst.name})")
    ui.ok(f"Custom mixins & plugins ready: {dest / 'profiles' / 'mixins'} · {dest / 'plugins'}")
    print()
    ui.info("Next: scaffold your first host (or add custom mixins under profiles/mixins/<name>/):")
    print(ui.paint("sakura", f"  {ctx.prog} init --preset server && {ctx.prog} bloom && {ctx.prog} weave --sync"))


def cmd_init(ctx: Context, args: argparse.Namespace) -> None:
    name = args.name or args.host
    if name == "common" or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name):
        ui.die(f"invalid host name '{name}'")

    host_dir = ctx.garden_root / "hosts" / name
    prof_dir = ctx.garden_root / "profiles" / "hosts" / name
    if (host_dir.exists() or prof_dir.exists()) and not args.force:
        ui.die(f"host '{name}' already exists (pass --force to overwrite)")

    available = mixin_lib.discover_mixins(ctx)
    if args.mixins:
        raw_mixins = [m.strip() for m in args.mixins.split(",") if m.strip()]
        unknown = [m for m in raw_mixins if m not in available]
        if unknown:
            ui.die(f"unknown mixin(s): {', '.join(unknown)} (available: {', '.join(sorted(available))})")
    else:
        raw_mixins = list(config.INIT_PRESETS[args.preset])

    selected: list[str] = []
    for m in raw_mixins:
        if args.no_binpkg and m == "binpkg":
            continue
        if m not in selected:
            selected.append(m)

    use_binpkg = "binpkg" in selected
    arch, is_native = system.detect_arch(args.arch)
    arch_label = "x86_64" if arch == "amd64" else "aarch64"

    hw = hardware.probe_hardware(arch) if (is_native and not getattr(args, "no_probe", False)) else None

    # Smart low-RAM auto-zram (only for binpkg hosts when using presets, never pulls Rust on --no-binpkg)
    auto_notes: list[str] = []
    if (
        hw is not None
        and not args.mixins
        and use_binpkg
        and not hw.is_container
        and 0 < hw.ram_gib <= hardware.LOW_RAM_ZRAM_GIB
        and "zram" in available
        and "zram" not in selected
    ):
        selected.append("zram")
        auto_notes.append(f"zram mixin auto-enabled ({hw.ram_gib:.1f} GiB RAM)")

    for m in selected:
        info = available[m]
        if arch not in info.arches:
            ui.die(f"mixin '{m}' does not support arch '{arch}' (supported: {', '.join(info.arches)})")

    if args.v3 and arch != "amd64":
        ui.die("--v3 only applies to amd64 hosts")
    native_v3 = hw.x86_64_v3 if hw is not None else (arch == "amd64" and is_native and system.detect_x86_64_v3())
    use_v3 = True if args.v3 else (False if args.no_v3 else native_v3)

    binpkg_variant = "arm64" if arch == "arm64" else ("x86-64-v3" if use_v3 else "x86-64")
    base_profile = (
        "gentoo:default/linux/amd64/23.0/desktop/plasma/systemd"
        if arch == "amd64" and "desktop-plasma" in selected
        else f"gentoo:default/linux/{arch}/23.0/systemd"
    )
    if use_binpkg:
        common_flags = "-march=x86-64-v3 -O2 -pipe" if (arch == "amd64" and use_v3) else "-O2 -pipe"
    else:
        common_flags = "-march=native -O2 -pipe" if arch == "amd64" else "-mcpu=native -O2 -pipe"

    if hw is not None:
        jobs, emerge_jobs = hardware.recommend_portage_jobs(hw.cpu_threads, hw.ram_gib)
        cpu_flags_line = hw.cpu_flags_line
    else:
        jobs = (os.cpu_count() or 2) if is_native else 2
        emerge_jobs = max(2, min(jobs, 4))
        cpu_flags_line = system.detect_cpu_flags(is_native)

    binhost_base, gentoo_mirrors, git_sync_uri = config.BINHOST_MIRRORS[args.binhost]

    ui.banner(f"✿ {ctx.brand} · Init ✦ host: {name} [{args.preset}]")
    if hw is not None:
        ui.heading(f"Hardware probe ({hw.form_factor} · {hw.cpu_threads}T · {hw.ram_gib:.1f} GiB RAM)")
        if hw.video_cards:
            ui.info(f"Detected GPU: {', '.join(hw.gpu_vendors)} -> VIDEO_CARDS=\"-* {' '.join(hw.video_cards)}\"")
        ui.info(f"RAM-safe build budget: MAKEOPTS=\"-j{jobs} -l{jobs}\" · --jobs {emerge_jobs}")

    prof_dir.mkdir(parents=True, exist_ok=True)
    host_dir.mkdir(parents=True, exist_ok=True)

    # 1. profiles/hosts/<name>/
    parent_lines = [base_profile, *[available[m].parent_ref for m in selected]]
    (prof_dir / "parent").write_text("\n".join(parent_lines) + "\n", encoding="utf-8")

    md_lines = [f"# Hardware & host-specific defaults for {name} ({arch_label})"]
    if cpu_flags_line:
        md_lines.append(cpu_flags_line)
    else:
        var = "CPU_FLAGS_X86" if arch == "amd64" else "CPU_FLAGS_ARM"
        md_lines.append(f"# Run 'cpuid2cpuflags' on {name} to populate {var}")
    if "desktop-plasma" in selected:
        if hw is not None and hw.video_cards:
            md_lines.append(f'VIDEO_CARDS="-* {" ".join(hw.video_cards)}"')
            auto_notes.append(f'VIDEO_CARDS="-* {" ".join(hw.video_cards)}"')
        else:
            md_lines.append('# VIDEO_CARDS="-* intel"  # Set your GPU drivers (amdgpu/radeonsi/nvidia/intel)')
    (prof_dir / "make.defaults").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    # Hardware-specific host packages, USE & services (keeps upstream mixins 100% lean!)
    host_pkgs: list[str] = []
    host_use_lines: list[str] = []
    host_svcs: list[str] = []
    if hw is not None and "desktop-plasma" in selected:
        if hw.has_battery:
            host_pkgs.append("sys-power/power-profiles-daemon")
            host_svcs.append("power-profiles-daemon.service")
            auto_notes.append("laptop battery -> power-profiles-daemon")
        if hw.has_bluetooth:
            host_use_lines.append("kde-plasma/plasma-meta bluetooth")
            host_svcs.append("bluetooth.service")
            auto_notes.append("Bluetooth controller -> plasma-meta bluetooth + bluetooth.service")
        if not hw.is_vm:
            if hw.has_wifi or any(v in hw.gpu_vendors for v in ("amd", "intel", "nvidia")):
                host_pkgs.append("sys-kernel/linux-firmware")
                auto_notes.append("bare-metal GPU/Wi-Fi -> sys-kernel/linux-firmware")
            if hw.cpu_vendor == "GenuineIntel" and arch == "amd64":
                host_pkgs.append("sys-firmware/intel-microcode")
                auto_notes.append("Intel CPU -> sys-firmware/intel-microcode")
            if "nvidia" in hw.gpu_vendors:
                host_pkgs.append("x11-drivers/nvidia-drivers")
                auto_notes.append("NVIDIA GPU -> x11-drivers/nvidia-drivers")

    pkg_lines = [
        f"# Host-only packages for {name} (prefix with '-' to exclude an inherited mixin package)",
        *sorted(set(host_pkgs)),
    ]
    (prof_dir / "packages").write_text("\n".join(pkg_lines) + "\n", encoding="utf-8")
    if host_use_lines:
        use_text = f"# Hardware-detected USE flags for {name}\n" + "\n".join(sorted(set(host_use_lines))) + "\n"
        (prof_dir / "package.use").write_text(use_text, encoding="utf-8")

    desc_path = ctx.garden_root / "profiles" / "profiles.desc"
    desc_text = desc_path.read_text(encoding="utf-8") if desc_path.is_file() else ""
    if f"hosts/{name}" not in desc_text:
        sep = "" if (not desc_text or desc_text.endswith("\n")) else "\n"
        desc_path.write_text(f"{desc_text}{sep}{arch:<7} hosts/{name:<15} exp\n", encoding="utf-8")

    # 2. hosts/<name>/ (rendered from external templates/)
    (host_dir / "make.conf").write_text(
        system.render_template(
            "host/make.conf.tmpl",
            host=name,
            arch_label=arch_label,
            common_flags=common_flags,
            jobs=jobs,
            emerge_jobs=emerge_jobs,
            gentoo_mirrors=gentoo_mirrors,
        ),
        encoding="utf-8",
    )

    binrepos_dir = host_dir / "binrepos.conf"
    if use_binpkg:
        binrepos_dir.mkdir(parents=True, exist_ok=True)
        (binrepos_dir / "gentoobinhost.conf").write_text(
            system.render_template(
                "host/gentoobinhost.conf.tmpl",
                binhost_base=binhost_base,
                arch=arch,
                binpkg_variant=binpkg_variant,
            ),
            encoding="utf-8",
        )
    elif binrepos_dir.is_dir():
        shutil.rmtree(binrepos_dir)

    repos_dir = host_dir / "repos.conf"
    gentoo_repo_conf = repos_dir / "gentoo.conf"
    if args.binhost != "ustc":
        repos_dir.mkdir(parents=True, exist_ok=True)
        gentoo_repo_conf.write_text(
            system.render_template("host/gentoo.conf.tmpl", git_sync_uri=git_sync_uri),
            encoding="utf-8",
        )
    elif gentoo_repo_conf.is_file():
        gentoo_repo_conf.unlink()

    required_overlays = sorted({ov for m in selected for ov in available[m].overlays})

    kw_dir = host_dir / "package.accept_keywords"
    use_dir = host_dir / "package.use"
    kw_dir.mkdir(parents=True, exist_ok=True)
    use_dir.mkdir(parents=True, exist_ok=True)
    ov_kw = kw_dir / "00-overlays"
    if "locez" in required_overlays:
        ov_kw.write_text(system.render_template("host/overlays.keywords.tmpl", arch=arch), encoding="utf-8")
    elif ov_kw.is_file():
        ov_kw.unlink()
    (kw_dir / "zz-autounmask").write_text("# Temporary emerge --autounmask-write inbox\n", encoding="utf-8")
    (use_dir / "zz-autounmask").write_text("# Temporary emerge --autounmask-write inbox\n", encoding="utf-8")

    # Mixin services & hardening /etc defaults are inherited live by bloom; only write host overrides here.
    svc_base = system.render_template("host/services.tmpl", host=name).rstrip("\n")
    if host_svcs:
        svc_base += "\n" + "\n".join(sorted(set(host_svcs)))
    (host_dir / "services").write_text(svc_base + "\n", encoding="utf-8")
    if "hardening" in selected:
        write_hardening_overrides(
            host_dir, args.ssh_port, containers=("containers" in selected), tsshd=("tsshd" in selected),
        )

    motd_path = host_dir / "etc" / "motd"
    motd_path.parent.mkdir(parents=True, exist_ok=True)
    motd_path.write_text(render_motd(ctx, name, arch_label, args.preset), encoding="utf-8")

    ui.ok(f"Created profile: {ctx.rel_display(prof_dir)} ({base_profile})")
    ui.ok(f"Selected mixins: {', '.join(selected)}")
    ui.ok(f"Created host dir: {ctx.rel_display(host_dir)}")
    if use_binpkg:
        ui.ok(f"Enabled Gentoo binpkg: {binpkg_variant} ({args.binhost})")
    if "hardening" in selected:
        ui.ok(f"Enabled hardening mixin defaults (port {args.ssh_port}; sshd + nftables + fail2ban)")
    for note in auto_notes:
        ui.ok(f"Auto-tuned: {note}")
    if required_overlays:
        ui.info(f"Selected mixins require overlay(s): {', '.join(required_overlays)} (ensure they are enabled in repos.conf)")
    print()
    flag = "" if name == socket.gethostname() else f" --host {name}"
    ui.info(f"Next: review {ctx.rel_display(host_dir)} & {ctx.rel_display(prof_dir)}, then run:")
    print(ui.paint("sakura", f"  {ctx.prog}{flag} bloom && {ctx.prog}{flag} weave --sync && {ctx.prog}{flag} bloom services"))
