"""Garden & host scaffolding (locezos seed / locezos init) driven by external templates."""

from __future__ import annotations

import argparse
import shutil
import socket
from pathlib import Path

from . import config, hardware, mix_ops, mixins as mixin_lib, system, ui
from .context import Context

def _common_gentoo_sync_uri(ctx: Context) -> str | None:
    for common in reversed(ctx.common_dirs):
        in_sec = False
        for ln in config.read_entries(common / "repos.conf/gentoo.conf"):
            if ln.startswith("["):
                in_sec = ln == "[gentoo]"
            elif in_sec and "=" in ln and ln.split("=", 1)[0].strip() == "sync-uri":
                return ln.split("=", 1)[1].strip() or None
    return None
def _write_file(path: Path, text: str | None) -> None:
    if text is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
def _update_profiles_desc(desc_path: Path, arch: str, host: str) -> None:
    target, entry = f"hosts/{host}", f"{arch:<7} hosts/{host:<15} exp"
    lines = desc_path.read_text(encoding="utf-8").splitlines() if desc_path.is_file() else []
    kept = [ln for ln in lines if not (len(p := ln.split()) >= 2 and not ln.lstrip().startswith("#") and p[1] == target)]
    _write_file(desc_path, "\n".join([*kept, entry]) + "\n")
def render_motd(ctx: Context, host: str, arch_label: str, preset: str) -> str:
    wish = "May your kernels boot clean & builds stay green" if preset == "desktop" else "May your uptime stay long & deploys stay clean"
    tagline = wish if ctx.prog == "locezos" else f"Powered by LocezOS · {wish}"
    title = f"✿  Welcome to {ctx.brand} · {host} ({arch_label})  ✦"
    w = max(len(title) + 4, len(tagline) + 8, 55)
    return f"╭{'─' * w}╮\n│  {title:<{w - 2}}│\n│     {tagline:<{w - 5}}│\n╰{'─' * w}╯\n"

def cmd_seed(ctx: Context, args: argparse.Namespace) -> None:
    dest = Path(args.path or f"~/{ctx.prog}-blooms").expanduser().resolve()
    repo_name = dest.name if args.name is None else args.name
    reserved = frozenset({"DEFAULT", "gentoo", ctx.repo_dst.name}) if (args.force and dest == ctx.garden_root.resolve()) else ctx.reserved_repos
    for bad, msg in (
        (dest == ctx.framework_root.resolve(), "cannot seed a garden repository inside the upstream LocezOS repository itself"),
        (repo_name in reserved or not config.REPO_NAME_RE.match(repo_name), f"invalid garden repo name '{repo_name}' (must be alphanumeric/dash/underscore and not reserved)"),
        ((dest / "profiles/repo_name").exists() and not args.force, f"garden repository already exists at {dest} (pass --force to overwrite scaffold files)"),
    ):
        if bad:
            ui.die(msg)
    ui.banner(f"✿ {ctx.brand} · Seed ✦ garden: {repo_name}")
    for sub in ("profiles/hosts", "plugins"):
        (dest / sub).mkdir(parents=True, exist_ok=True)
    tv = {"repo_name": repo_name, "upstream_repo": ctx.repo_dst.name, "prog": ctx.prog, "brand": ctx.brand}
    for rel, tname in (("metadata/layout.conf", "garden/layout.conf.tmpl"), ("profiles/mixins/README.md", "garden/mixins-README.md.tmpl"), (f"hosts/common/repos.conf/{repo_name}.conf", "garden/repo.conf.tmpl"), ("Makefile", "garden/Makefile.tmpl"), ("README.md", "garden/README.md.tmpl")):
        _write_file(dest / rel, system.render_template(tname, **tv))
    for rel, txt in (("profiles/repo_name", f"{repo_name}\n"), ("profiles/profiles.desc", f"# Host profiles for {repo_name} (populated automatically by '{ctx.prog} init')\n"), (".gitignore", "*.bak\n*~\n.*.swp\n")):
        _write_file(dest / rel, txt)
    if not (dest / ".git").exists() and shutil.which("git"):
        system.run(["git", "-C", str(dest), "init", "-b", "main"], capture=True)
        ui.ok(f"Initialized git repository at {dest}")
    if not args.no_link:
        _write_file(cfg := config.GARDEN_CONFIG_PATHS[0], f"{dest}\n")
        ui.ok(f"Linked default garden ({cfg}) -> {dest}")
    ui.ok(f"Created Portage garden repo '{repo_name}' (masters = gentoo {ctx.repo_dst.name})")
    ui.ok(f"Custom mixins & plugins ready: {dest / 'profiles/mixins'} · {dest / 'plugins'}")
    ui.info("\nNext: scaffold your first host (or add custom mixins under profiles/mixins/<name>/):")
    print(ui.paint("sakura", f"  {ctx.prog} init --preset server && {ctx.prog} bloom && {ctx.prog} weave --sync"))

def cmd_init(ctx: Context, args: argparse.Namespace) -> None:
    local_hn, name, ssh_port = socket.gethostname(), getattr(args, "init_host", None) or args.host, args.ssh_port
    want_probe, want_portable = bool(getattr(args, "probe", False)), bool(getattr(args, "portable", False))
    host_dir, prof_dir = ctx.garden_root / "hosts" / name, ctx.garden_root / "profiles/hosts" / name
    for bad, msg in (
        (name == "common" or not config.HOST_NAME_RE.match(name), f"invalid host name '{name}'"),
        (name != local_hn and not want_probe and not want_portable, f"target host '{name}' differs from local hostname '{local_hn}' — pass --probe on target or --portable for offline scaffolding"),
        ((host_dir.exists() or prof_dir.exists()) and not args.force, f"host '{name}' already exists (pass --force to overwrite)"),
    ):
        if bad:
            ui.die(msg)
    ssh_port = system.parse_port(ssh_port, "--ssh-port")
    available = mixin_lib.discover_mixins(ctx)
    presets, _ = config.load_presets(ctx.framework_root, ctx.garden_root)
    from_host = getattr(args, "from_host", None)
    src_spec = system.resolve_host(ctx, from_host) if from_host else None
    if args.mixins:
        raw_mixins = [m.strip() for m in args.mixins.split(",") if m.strip()]
    elif src_spec is not None:
        raw_mixins = system.active_mixin_names(src_spec)
    elif args.preset in presets:
        raw_mixins = list(presets[args.preset])
    else:
        ui.die(f"unknown preset '{args.preset}' (available: {', '.join(sorted(presets))})")
    if unknown := [m for m in raw_mixins if m not in available]:
        ui.die(f"unknown mixin(s): {', '.join(unknown)} (available: {', '.join(sorted(available))})")
    selected = list(dict.fromkeys(m for m in raw_mixins if not (args.no_binpkg and m == "binpkg")))
    arch, is_native = system.detect_arch(args.arch)
    arch_label = "x86_64" if arch == "amd64" else "aarch64"
    if (want_probe and not is_native) or (args.v3 and arch != "amd64"):
        ui.die("--v3 only applies to amd64 hosts" if (args.v3 and arch != "amd64") else f"--probe cannot be used for cross-arch host (target={arch})")
    hw = hardware.probe_hardware(arch) if (is_native and not want_portable) else None
    hw_tuning = hardware.evaluate_hardware_rules(ctx, hw, selected_mixins=selected, preset_mode=not args.mixins and not from_host) if hw else hardware.HardwareTuning((), (), (), (), ())
    selected.extend(m for m in hw_tuning.mixins if m in available and m not in selected)
    for m in selected:
        if arch not in available[m].arches:
            ui.die(f"mixin '{m}' does not support arch '{arch}' (supported: {', '.join(available[m].arches)})")
    use_binpkg, use_v3 = "binpkg" in selected, (True if args.v3 else (False if args.no_v3 else bool(hw and hw.x86_64_v3)))
    binpkg_variant = "arm64" if arch == "arm64" else ("x86-64-v3" if use_v3 else "x86-64")
    base_profile = "gentoo:default/linux/amd64/23.0/desktop/plasma/systemd" if (arch == "amd64" and "desktop-plasma" in selected) else f"gentoo:default/linux/{arch}/23.0/systemd"
    common_flags = ("-march=x86-64-v3 -O2 -pipe" if (arch == "amd64" and use_v3) else "-O2 -pipe") if use_binpkg else ("-march=native -O2 -pipe" if arch == "amd64" else "-mcpu=native -O2 -pipe")
    jobs, emerge_jobs = hardware.recommend_portage_jobs(hw.cpu_threads, hw.ram_gib) if hw else (2, 2)
    binhost_base, gentoo_mirrors, git_sync_uri = config.BINHOST_MIRRORS[args.binhost]
    ui.banner(f"✿ {ctx.brand} · Init ✦ host: {name} [{f'from:{from_host}' if from_host else args.preset} · {'probed' if hw else 'portable'}]")
    if not ctx.is_split_garden and (ctx.framework_root / ".git").exists():
        ui.info(f"Tip: scaffolding inside framework repo — run '{ctx.prog} seed' for a personal garden & clean updates")
    if hw:
        ui.heading(f"Hardware probe ({hw.form_factor} · {hw.cpu_threads}T · {hw.ram_gib:.1f} GiB RAM)")
        if hw.video_cards:
            ui.info(f'Detected GPU: {", ".join(hw.gpu_vendors)} -> VIDEO_CARDS="-* {" ".join(hw.video_cards)}"')
    ui.info(f'{"RAM-safe build budget" if hw else "Portable mode (skipped local hardware probe)"}: MAKEOPTS="-j{jobs} -l{jobs}" · --jobs {emerge_jobs}')
    auto_notes = list(hw_tuning.notes)
    md_lines = [f"# Hardware & host-specific defaults for {name} ({arch_label})", (hw.cpu_flags_line if hw and hw.cpu_flags_line else f"# Run 'cpuid2cpuflags' on {name} to populate {'CPU_FLAGS_X86' if arch == 'amd64' else 'CPU_FLAGS_ARM'}")]
    if "desktop-plasma" in selected:
        vc = f'VIDEO_CARDS="-* {" ".join(hw.video_cards)}"' if (hw and hw.video_cards) else '# VIDEO_CARDS="-* intel"  # Set your GPU drivers (amdgpu/radeonsi/nvidia/intel)'
        md_lines.append(vc)
        if hw and hw.video_cards:
            auto_notes.append(vc)
    required_overlays = sorted({ov for m in selected for ov in available[m].overlays})
    distro_ovs = [ov for ov in required_overlays if ov in config.DISTRO_OVERLAYS]
    svc_text = system.render_template("host/services.tmpl", host=name).rstrip("\n")
    for dst, content in (
        (prof_dir / "parent", "\n".join([base_profile, *(available[m].parent_ref for m in selected)]) + "\n"),
        (prof_dir / "make.defaults", "\n".join(md_lines) + "\n"),
        (prof_dir / "packages", "\n".join([f"# Host-only packages for {name} (prefix with '-' to exclude an inherited mixin package)", *hw_tuning.packages]) + "\n"),
        (prof_dir / "package.use", (f"# Hardware-detected USE flags for {name}\n" + "\n".join(hw_tuning.package_use) + "\n") if hw_tuning.package_use else None),
        (host_dir / "make.conf", system.render_template("host/make.conf.tmpl", host=name, arch_label=arch_label, common_flags=common_flags, jobs=jobs, emerge_jobs=emerge_jobs, gentoo_mirrors=gentoo_mirrors)),
        (host_dir / "repos.conf/gentoo.conf", system.render_template("host/gentoo.conf.tmpl", git_sync_uri=git_sync_uri) if git_sync_uri != _common_gentoo_sync_uri(ctx) else None),
        (host_dir / "package.accept_keywords/00-overlays", "\n\n".join(system.render_template("host/overlays.keywords.tmpl", overlay=ov, arch=arch).rstrip("\n") for ov in distro_ovs) + "\n" if distro_ovs else None),
        (host_dir / "package.accept_keywords/zz-autounmask", "# Temporary emerge --autounmask-write inbox\n"),
        (host_dir / "package.use/zz-autounmask", "# Temporary emerge --autounmask-write inbox\n"),
        (host_dir / "services", (f"{svc_text}\n" + "\n".join(hw_tuning.services) if hw_tuning.services else svc_text) + "\n"),
        (host_dir / "etc/motd", render_motd(ctx, name, arch_label, args.preset)),
    ):
        _write_file(dst, content)
    _update_profiles_desc(ctx.garden_root / "profiles/profiles.desc", arch, name)
    if use_binpkg:
        _write_file(host_dir / "binrepos.conf/gentoobinhost.conf", system.render_template("host/gentoobinhost.conf.tmpl", binhost_base=binhost_base, arch=arch, binpkg_variant=binpkg_variant))
    elif (host_dir / "binrepos.conf").is_dir():
        shutil.rmtree(host_dir / "binrepos.conf")
    host_toml, src_toml = host_dir / "host.toml", (src_spec.host_dir / "host.toml" if src_spec else None)
    if src_toml and src_toml.is_file():
        if src_toml.resolve() != host_toml.resolve():
            shutil.copyfile(src_toml, host_toml)
        if ssh_port != 22:
            src_cfg = system.load_toml(src_toml)
            net = src_cfg.get("network", {}) if isinstance(src_cfg.get("network"), dict) else {}
            mix_ops.write_host_network_config(ctx, system.resolve_host(ctx, name), ssh_port=ssh_port, open_tcp_ports=[str(p) for p in net.get("open_tcp_ports", ())], open_udp_ports=[str(p) for p in net.get("open_udp_ports", ())], forward_policy=str(net.get("forward_policy", "drop")), explicit_forward_policy=("forward_policy" in net and net["forward_policy"] is not None))
    else:
        _write_file(host_toml, f"# Declarative host parameters (cross-module wiring for hardening/nftables/fail2ban/sshd)\n[network]\nssh_port = {ssh_port}\n" if ssh_port != 22 else None)
    with_ov = bool(getattr(args, "with_overlays", False))
    if required_overlays and with_ov:
        mix_ops.ensure_overlays(ctx, system.resolve_host(ctx, name), tuple(required_overlays), auto_add=True, source_label=f"Init host '{name}'")
    for msg in (f"Created profile: {ctx.rel_display(prof_dir)} ({base_profile})", f"Selected mixins: {', '.join(selected)}", f"Created host dir: {ctx.rel_display(host_dir)}", *([f"Enabled Gentoo binpkg: {binpkg_variant} ({args.binhost})"] if use_binpkg else []), *([f"Enabled hardening mixin defaults (port {ssh_port}; sshd + nftables + fail2ban)"] if "hardening" in selected else []), *(f"Auto-tuned: {n}" for n in auto_notes)):
        ui.ok(msg)
    if required_overlays and not with_ov:
        ui.info(f"Selected mixins require overlay(s): {', '.join(required_overlays)} (pass --with-overlays or declare in repos.conf)")
    flag = "" if name == local_hn else f" --host {name}"
    ui.info(f"\nNext: review {ctx.rel_display(host_dir)} & {ctx.rel_display(prof_dir)}, then run:")
    print(ui.paint("sakura", f"  {ctx.prog}{flag} bloom && {ctx.prog}{flag} weave --sync && {ctx.prog}{flag} bloom services"))
