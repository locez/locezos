"""Zero-dependency Linux hardware probing via /proc and /sys for smart `locezos init` tuning."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path

from . import system, ui
from .context import Context

# PCI vendor ID -> (vendor_key, Portage VIDEO_CARDS tokens)
GPU_VENDOR_MAP: dict[str, tuple[str, tuple[str, ...]]] = {
    "0x1002": ("amd", ("amdgpu", "radeonsi")),
    "0x8086": ("intel", ("intel",)),
    "0x10de": ("nvidia", ("nvidia",)),
    "0x1af4": ("virtio", ("virgl",)),
    "0x15ad": ("vmware", ("vmware",)),
    "0x1b36": ("qemu", ("virgl",)),
    "0x1234": ("qemu", ("fbdev",)),
}

# /proc/cpuinfo flag -> Gentoo CPU_FLAGS_X86 token (fallback when cpuid2cpuflags is absent)
X86_FLAG_MAP: dict[str, str] = {
    "aes": "aes",
    "avx": "avx",
    "avx2": "avx2",
    "avx512f": "avx512f",
    "avx512dq": "avx512dq",
    "avx512ifma": "avx512ifma",
    "avx512cd": "avx512cd",
    "avx512bw": "avx512bw",
    "avx512vl": "avx512vl",
    "avx512vbmi": "avx512vbmi",
    "avx512_vbmi2": "avx512_vbmi2",
    "avx512_vnni": "avx512_vnni",
    "avx512_bitalg": "avx512_bitalg",
    "avx512_vpopcntdq": "avx512_vpopcntdq",
    "avx512_bf16": "avx512_bf16",
    "avx_vnni": "avx_vnni",
    "bmi1": "bmi1",
    "bmi2": "bmi2",
    "f16c": "f16c",
    "fma": "fma3",
    "mmx": "mmx",
    "mmxext": "mmxext",
    "pclmulqdq": "pclmul",
    "popcnt": "popcnt",
    "rdrand": "rdrand",
    "sha_ni": "sha",
    "sse": "sse",
    "sse2": "sse2",
    "pni": "sse3",
    "ssse3": "ssse3",
    "sse4_1": "sse4_1",
    "sse4_2": "sse4_2",
    "sse4a": "sse4a",
    "vpclmulqdq": "vpclmulqdq",
}

ARM_FLAG_MAP: dict[str, str] = {
    "aes": "aes",
    "crc32": "crc32",
    "edsp": "edsp",
    "asimd": "neon",
    "neon": "neon",
    "sha1": "sha1",
    "sha2": "sha2",
    "thumb": "thumb",
    "vfp": "vfp",
    "vfpv3": "vfpv3",
    "vfpv4": "vfpv4",
}

LOW_RAM_ZRAM_GIB = 4.5


@dataclass(frozen=True)
class HardwareProfile:
    arch: str
    cpu_threads: int
    cpu_vendor: str
    cpu_flags_line: str | None
    x86_64_v3: bool
    ram_gib: float
    is_vm: bool
    is_container: bool
    gpu_vendors: tuple[str, ...]
    video_cards: tuple[str, ...]
    has_battery: bool
    has_bluetooth: bool
    has_wifi: bool
    is_efi: bool

    @property
    def form_factor(self) -> str:
        if self.is_container:
            return "container"
        if self.is_vm:
            return "vm"
        return "laptop" if self.has_battery else "bare-metal"


def cpu_flags_from_procinfo(arch: str, cpuinfo_text: str) -> str | None:
    """Derive CPU_FLAGS_X86 or CPU_FLAGS_ARM from /proc/cpuinfo when cpuid2cpuflags is absent."""
    if arch == "amd64":
        for line in cpuinfo_text.splitlines():
            if line.startswith("flags"):
                raw_flags = set(line.split(":", 1)[1].split())
                mapped = sorted({X86_FLAG_MAP[f] for f in raw_flags if f in X86_FLAG_MAP})
                if "sse" in mapped and "mmx" in mapped:
                    mapped = sorted(set(mapped) | {"mmxext"})
                return f'CPU_FLAGS_X86="{" ".join(mapped)}"' if mapped else None
    elif arch == "arm64":
        for line in cpuinfo_text.splitlines():
            if line.startswith("Features"):
                raw_flags = set(line.split(":", 1)[1].split())
                mapped = sorted({ARM_FLAG_MAP[f] for f in raw_flags if f in ARM_FLAG_MAP})
                return f'CPU_FLAGS_ARM="{" ".join(mapped)}"' if mapped else None
    return None


def recommend_portage_jobs(cpu_threads: int, ram_gib: float) -> tuple[int, int]:
    """Return (make_jobs, emerge_jobs) following Gentoo's ~2 GiB/job OOM-safety rule."""
    threads = max(1, cpu_threads)
    if ram_gib <= 0:
        make_jobs = min(threads, 2)
        return make_jobs, max(1, min(make_jobs, 2))
    ram_cap = max(1, int(ram_gib // 2))
    make_jobs = max(1, min(threads, ram_cap))
    emerge_jobs = 1 if ram_gib < 4.0 else max(2, min(make_jobs, 4))
    return make_jobs, emerge_jobs


def _parse_mem_gib(meminfo_path: Path) -> float:
    if not meminfo_path.is_file():
        return 0.0
    for line in meminfo_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return round(int(parts[1]) / (1024 * 1024), 1)
    return 0.0


def _detect_gpus(sys_root: Path) -> tuple[tuple[str, ...], tuple[str, ...]]:
    pci_dir = sys_root / "bus" / "pci" / "devices"
    if not pci_dir.is_dir():
        return (), ()
    vendors: list[str] = []
    cards: list[str] = []
    for dev in sorted(pci_dir.iterdir()):
        cls_f = dev / "class"
        ven_f = dev / "vendor"
        if not (cls_f.is_file() and ven_f.is_file()):
            continue
        cls = cls_f.read_text(encoding="utf-8", errors="replace").strip().lower()
        # 0x0300xx = VGA compatible controller, 0x0302xx = 3D controller
        if not cls.startswith(("0x0300", "0x0302")):
            continue
        ven = ven_f.read_text(encoding="utf-8", errors="replace").strip().lower()
        info = GPU_VENDOR_MAP.get(ven)
        if not info:
            continue
        vkey, vcards = info
        if vkey not in vendors:
            vendors.append(vkey)
        for c in vcards:
            if c not in cards:
                cards.append(c)
    return tuple(vendors), tuple(cards)


def _detect_battery(sys_root: Path) -> bool:
    ps_dir = sys_root / "class" / "power_supply"
    if not ps_dir.is_dir():
        return False
    for entry in ps_dir.iterdir():
        tfile = entry / "type"
        if tfile.is_file() and tfile.read_text(encoding="utf-8", errors="replace").strip().lower() == "battery":
            return True
    return False


def _detect_container() -> bool:
    return Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()


def probe_hardware(
    arch: str,
    *,
    proc_root: Path = Path("/proc"),
    sys_root: Path = Path("/sys"),
    use_cpuid_bin: bool = True,
) -> HardwareProfile:
    """Inspect local Linux hardware purely via /proc & /sys (with optional cpuid2cpuflags)."""
    cpuinfo_path = proc_root / "cpuinfo"
    cpuinfo_text = cpuinfo_path.read_text(encoding="utf-8", errors="replace") if cpuinfo_path.is_file() else ""

    vendor = "ARM" if arch == "arm64" else "unknown"
    flags: set[str] = set()
    for line in cpuinfo_text.splitlines():
        if line.startswith("vendor_id") and ":" in line:
            vendor = line.split(":", 1)[1].strip()
        elif line.startswith("flags") and ":" in line and not flags:
            flags = set(line.split(":", 1)[1].split())

    x86_v3 = (
        arch == "amd64"
        and {"avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "movbe", "xsave"}.issubset(flags)
        and bool(flags & {"abm", "lzcnt"})
    )
    cpu_flags_line = system.detect_cpu_flags(True) if use_cpuid_bin else None
    if not cpu_flags_line:
        cpu_flags_line = cpu_flags_from_procinfo(arch, cpuinfo_text)

    ram_gib = _parse_mem_gib(proc_root / "meminfo")
    is_container = _detect_container()
    is_vm = is_container or ("hypervisor" in flags)
    gpu_vendors, video_cards = _detect_gpus(sys_root)
    has_battery = _detect_battery(sys_root)
    bt_dir = sys_root / "class" / "bluetooth"
    has_bluetooth = bt_dir.is_dir() and any(bt_dir.glob("hci*"))
    net_dir = sys_root / "class" / "net"
    has_wifi = net_dir.is_dir() and any((d / "wireless").is_dir() for d in net_dir.iterdir())
    is_efi = (sys_root / "firmware" / "efi").is_dir()

    return HardwareProfile(
        arch=arch,
        cpu_threads=os.cpu_count() or 2,
        cpu_vendor=vendor,
        cpu_flags_line=cpu_flags_line,
        x86_64_v3=x86_v3,
        ram_gib=ram_gib,
        is_vm=is_vm,
        is_container=is_container,
        gpu_vendors=gpu_vendors,
        video_cards=video_cards,
        has_battery=has_battery,
        has_bluetooth=has_bluetooth,
        has_wifi=has_wifi,
        is_efi=is_efi,
    )


def cmd_probe(ctx: Context, args: argparse.Namespace) -> None:
    arch, _ = system.detect_arch("auto")
    hw = probe_hardware(arch)
    make_jobs, emerge_jobs = recommend_portage_jobs(hw.cpu_threads, hw.ram_gib)

    if args.json:
        payload = {
            **asdict(hw),
            "form_factor": hw.form_factor,
            "recommended_make_jobs": make_jobs,
            "recommended_emerge_jobs": emerge_jobs,
            "recommend_zram": (not hw.is_container and 0 < hw.ram_gib <= LOW_RAM_ZRAM_GIB),
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    ui.banner(f"✿ {ctx.brand} · Hardware Probe ✦ {hw.arch} ({hw.form_factor})")
    v3_tag = " · x86-64-v3" if hw.x86_64_v3 else ""
    ui.ok(f"CPU      {hw.cpu_threads} threads · {hw.cpu_vendor}{v3_tag}")
    if hw.cpu_flags_line:
        ui.info(f"         {hw.cpu_flags_line}")
    ui.ok(f"Memory   {hw.ram_gib:.1f} GiB RAM -> MAKEOPTS=\"-j{make_jobs} -l{make_jobs}\" · --jobs {emerge_jobs}")
    if hw.video_cards:
        ui.ok(f"GPU      {', '.join(hw.gpu_vendors)} -> VIDEO_CARDS=\"-* {' '.join(hw.video_cards)}\"")
    else:
        ui.info("GPU      none / headless")
    caps = [
        f"EFI {'✓' if hw.is_efi else '✗'}",
        f"Battery {'✓' if hw.has_battery else '✗'}",
        f"Bluetooth {'✓' if hw.has_bluetooth else '✗'}",
        f"Wi-Fi {'✓' if hw.has_wifi else '✗'}",
    ]
    ui.ok(f"Caps     {' · '.join(caps)}")
    if not hw.is_container and 0 < hw.ram_gib <= LOW_RAM_ZRAM_GIB:
        ui.info("Tuning   Low RAM (<=4.5 GiB) -> 'init' auto-enables 'zram' mixin when binpkg is on")
