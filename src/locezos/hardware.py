"""Zero-dependency Linux hardware probing via /proc and /sys for smart `locezos seed host` tuning."""

from __future__ import annotations

import argparse
from dataclasses import asdict, make_dataclass
import json
import math
import os
from pathlib import Path

from . import system, ui
from .context import Context

GPU_VENDOR_MAP: dict[str, tuple[str, tuple[str, ...]]] = {
    "0x1002": ("amd", ("amdgpu", "radeonsi")), "0x8086": ("intel", ("intel",)), "0x10de": ("nvidia", ("nvidia",)),
    "0x1af4": ("virtio", ("virgl",)), "0x15ad": ("vmware", ("vmware",)), "0x1b36": ("qemu", ("virgl",)), "0x1234": ("qemu", ("fbdev",)),
}
_X86_ID = frozenset("aes avx avx2 avx512f avx512dq avx512ifma avx512cd avx512bw avx512vl avx512vbmi avx512_vbmi2 avx512_vnni avx512_bitalg avx512_vpopcntdq avx512_bf16 avx_vnni bmi1 bmi2 f16c mmx mmxext popcnt rdrand sse sse2 ssse3 sse4_1 sse4_2 sse4a vpclmulqdq".split())
_X86_ALIAS = {"fma": "fma3", "pclmulqdq": "pclmul", "sha_ni": "sha", "pni": "sse3"}
_ARM_ID = frozenset("aes crc32 edsp neon sha1 sha2 thumb vfp vfpv3 vfpv4".split())
_ARM_ALIAS = {"asimd": "neon"}
LOW_RAM_ZRAM_GIB = 4.5

HardwareProfile = make_dataclass(
    "HardwareProfile",
    [("arch", str), ("cpu_threads", int), ("cpu_vendor", str), ("cpu_flags_line", str | None), ("x86_64_v3", bool),
     ("ram_gib", float), ("is_vm", bool), ("is_container", bool), ("gpu_vendors", tuple[str, ...]), ("video_cards", tuple[str, ...]),
     ("has_battery", bool), ("has_bluetooth", bool), ("has_wifi", bool), ("is_efi", bool)],
    namespace={"form_factor": property(lambda self: "container" if self.is_container else ("vm" if self.is_vm else ("laptop" if self.has_battery else "bare-metal")))},
    frozen=True,
)
HardwareTuning = make_dataclass(
    "HardwareTuning",
    [("mixins", tuple[str, ...]), ("packages", tuple[str, ...]), ("package_use", tuple[str, ...]), ("services", tuple[str, ...]), ("notes", tuple[str, ...])],
    frozen=True,
)

def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
def _scandir_entries(path: Path) -> list[os.DirEntry[str]]:
    try:
        with os.scandir(path) as it:
            return sorted(it, key=lambda e: e.name)
    except OSError:
        return []
def cpu_flags_from_procinfo(arch: str, cpuinfo_text: str) -> str | None:
    if not (spec := {"amd64": ("flags", _X86_ID, _X86_ALIAS, "CPU_FLAGS_X86"), "arm64": ("Features", _ARM_ID, _ARM_ALIAS, "CPU_FLAGS_ARM")}.get(arch)):
        return None
    prefix, id_set, aliases, var = spec
    for line in cpuinfo_text.splitlines():
        if line.startswith(prefix) and ":" in line:
            mapped = {aliases.get(f, f) for f in line.split(":", 1)[1].split() if f in id_set or f in aliases}
            if arch == "amd64" and {"sse", "mmx"} <= mapped:
                mapped.add("mmxext")
            return f'{var}="{" ".join(sorted(mapped))}"' if mapped else None
    return None
def recommend_portage_jobs(cpu_threads: int, ram_gib: float) -> tuple[int, int]:
    threads = max(1, cpu_threads)
    if ram_gib <= 0:
        mj = min(threads, 2)
        return mj, min(mj, 2)
    mj = max(1, min(threads, max(1, int(ram_gib // 2))))
    return mj, (1 if ram_gib < 4.0 else min(mj, 4))
def _detect_container() -> bool:
    return Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()

def probe_hardware(arch: str, *, proc_root: Path = Path("/proc"), sys_root: Path = Path("/sys"), use_cpuid_bin: bool = True) -> HardwareProfile:
    cpuinfo = _read_text(proc_root / "cpuinfo")
    vendor, flags, proc_cpus = ("ARM" if arch == "arm64" else "unknown"), set(), 0
    for ln in cpuinfo.splitlines():
        if ":" not in ln:
            continue
        if ln.startswith("processor"):
            proc_cpus += 1
        elif ln.startswith("vendor_id"):
            vendor = ln.split(":", 1)[1].strip()
        elif ln.startswith("flags") and not flags:
            flags = set(ln.split(":", 1)[1].split())
    ram_gib = next((round(int(p[1]) / (1024 * 1024), 1) for ln in _read_text(proc_root / "meminfo").splitlines() if ln.startswith("MemTotal:") and len(p := ln.split()) >= 2 and p[1].isdigit()), 0.0)
    is_live = proc_root == Path("/proc") and sys_root == Path("/sys")
    is_container = _detect_container() if is_live else ((proc_root.parent / ".dockerenv").exists() or (proc_root.parent / "run/.containerenv").exists())
    vendors, cards = [], []
    for dev in _scandir_entries(sys_root / "bus/pci/devices"):
        dev_p = Path(dev.path)
        if _read_text(dev_p / "class").strip().lower().startswith(("0x0300", "0x0302")) and (info := GPU_VENDOR_MAP.get(_read_text(dev_p / "vendor").strip().lower())):
            if info[0] not in vendors:
                vendors.append(info[0])
            cards.extend(c for c in info[1] if c not in cards)
    try:
        is_efi = (sys_root / "firmware/efi").is_dir()
    except OSError:
        is_efi = False
    return HardwareProfile(
        arch=arch,
        cpu_threads=(proc_cpus or os.cpu_count() or 2) if proc_root == Path("/proc") else (proc_cpus or 1),
        cpu_vendor=vendor,
        cpu_flags_line=(system.detect_cpu_flags(True) if use_cpuid_bin else None) or cpu_flags_from_procinfo(arch, cpuinfo),
        x86_64_v3=arch == "amd64" and {"avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "movbe", "xsave"} <= flags and bool(flags & {"abm", "lzcnt"}),
        ram_gib=ram_gib, is_vm=is_container or ("hypervisor" in flags), is_container=is_container,
        gpu_vendors=tuple(vendors), video_cards=tuple(cards),
        has_battery=any(_read_text(Path(e.path) / "type").strip().lower() == "battery" for e in _scandir_entries(sys_root / "class/power_supply")),
        has_bluetooth=any(e.name.startswith("hci") for e in _scandir_entries(sys_root / "class/bluetooth")),
        has_wifi=any((Path(e.path) / "wireless").is_dir() for e in _scandir_entries(sys_root / "class/net")),
        is_efi=is_efi,
    )

def load_hardware_rules(ctx: Context) -> dict[str, dict]:
    return system.load_merged_toml(ctx, "profiles/hardware.toml")
def _eval_atom_pred(pred: str, hw: HardwareProfile, selected: set[str], preset_mode: bool) -> bool:
    p = pred.strip()
    if p.startswith("not:"):
        return not _eval_atom_pred(p[4:], hw, selected, preset_mode)
    simple = {"bare_metal": not hw.is_vm and not hw.is_container, "vm": hw.is_vm, "container": hw.is_container, "has_battery": hw.has_battery, "has_bluetooth": hw.has_bluetooth, "has_wifi": hw.has_wifi, "is_efi": hw.is_efi, "preset_mode": preset_mode}
    if p in simple:
        return simple[p]
    key, sep, val = p.partition(":")
    if not sep or not val:
        return False
    if key in ("ram_le", "ram_ge"):
        try:
            num = float(val)
        except ValueError:
            return False
        return math.isfinite(num) and (0 < hw.ram_gib <= num if key == "ram_le" else hw.ram_gib >= num)
    ops = {"arch": lambda v: hw.arch == v, "cpu": lambda v: hw.cpu_vendor == v, "gpu": lambda v: v in hw.gpu_vendors, "any_gpu": lambda v: bool({x.strip() for x in v.split(",") if x.strip()} & set(hw.gpu_vendors)), "mixin": lambda v: v in selected}
    return ops[key](val) if key in ops else False
def evaluate_hardware_rules(ctx: Context, hw: HardwareProfile, *, selected_mixins: list[str], preset_mode: bool) -> HardwareTuning:
    selected, add_m, add_p, add_u, add_s, notes = set(selected_mixins), [], [], [], [], []
    for name, rule in load_hardware_rules(ctx).items():
        if not isinstance(when := rule.get("when"), list) or not all(any(_eval_atom_pred(o, hw, selected, preset_mode) for o in c.split("|") if o.strip()) for c in when):
            continue
        for m in (rule.get("mixins") if isinstance(rule.get("mixins"), list) else ()):
            if m not in selected and m not in add_m:
                add_m.append(m)
                selected.add(m)
        for dst, key in ((add_p, "packages"), (add_u, "package_use"), (add_s, "services")):
            if isinstance(vals := rule.get(key), list):
                dst.extend(vals)
        notes.append(str(rule.get("note", name)))
    return HardwareTuning(tuple(add_m), tuple(sorted(set(add_p))), tuple(sorted(set(add_u))), tuple(sorted(set(add_s))), tuple(notes))

def cmd_probe(ctx: Context, args: argparse.Namespace) -> None:
    hw = probe_hardware(system.detect_arch("auto")[0])
    mj, ej = recommend_portage_jobs(hw.cpu_threads, hw.ram_gib)
    if args.json:
        print(json.dumps({**asdict(hw), "form_factor": hw.form_factor, "recommended_make_jobs": mj, "recommended_emerge_jobs": ej, "recommend_zram": (not hw.is_container and 0 < hw.ram_gib <= LOW_RAM_ZRAM_GIB)}, indent=2, ensure_ascii=False))
        return
    ui.banner(f"✿ {ctx.brand} · Hardware Probe ✦ {hw.arch} ({hw.form_factor})")
    ui.ok(f"CPU      {hw.cpu_threads} threads · {hw.cpu_vendor}{' · x86-64-v3' if hw.x86_64_v3 else ''}")
    if hw.cpu_flags_line:
        ui.info(f"         {hw.cpu_flags_line}")
    ui.ok(f'Memory   {hw.ram_gib:.1f} GiB RAM -> MAKEOPTS="-j{mj} -l{mj}" · --jobs {ej}')
    if hw.video_cards:
        ui.ok(f'GPU      {", ".join(hw.gpu_vendors)} -> VIDEO_CARDS="-* {" ".join(hw.video_cards)}"')
    else:
        ui.info("GPU      none / headless")
    ui.ok("Caps     " + " · ".join(f"{k} {'✓' if v else '✗'}" for k, v in (("EFI", hw.is_efi), ("Battery", hw.has_battery), ("Bluetooth", hw.has_bluetooth), ("Wi-Fi", hw.has_wifi))))
    if not hw.is_container and 0 < hw.ram_gib <= LOW_RAM_ZRAM_GIB:
        ui.info("Tuning   Low RAM (<=4.5 GiB) -> 'seed host' auto-enables 'zram' mixin when binpkg is on")
