"""Standalone NVRTC compiler: aurelia_clouds/cumulus.cu -> aurelia_clouds/cumulus.ptx.

Zero external repository dependencies. Locates NVRTC DLLs in order:
  1. CUDA_NVRTC_DIR environment variable
  2. <repo>/tools/nvrtc/
  3. CUDA_PATH/bin (if CUDA Toolkit is installed)

Usage:
  python tools/compile_ptx.py            # compile and overwrite aurelia_clouds/cumulus.ptx
  python tools/compile_ptx.py --check    # compile in memory and verify PTX matches on-disk cumulus.ptx
"""
from ctypes import WinDLL, byref, c_char_p, c_int, c_size_t, c_void_p, create_string_buffer
import hashlib
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADDON_DIR = ROOT / "aurelia_clouds"
CU_PATH = ADDON_DIR / "cumulus.cu"
PTX_PATH = ADDON_DIR / "cumulus.ptx"
REQUIRED_KERNELS = ("probe", "puffs", "weather_puffs", "apply_mask", "illuminate")


def find_nvrtc_dir() -> Path:
    candidates = []
    if os.environ.get("CUDA_NVRTC_DIR"):
        candidates.append(Path(os.environ["CUDA_NVRTC_DIR"]))
    candidates.append(ROOT / "tools" / "nvrtc")
    if os.environ.get("CUDA_PATH"):
        candidates.append(Path(os.environ["CUDA_PATH"]) / "bin")
    for cand in candidates:
        if cand.is_dir() and any(cand.glob("nvrtc64_*.dll")):
            return cand
    raise FileNotFoundError(
        "Could not locate nvrtc64_*.dll. Place NVRTC DLLs in tools/nvrtc/ or set CUDA_NVRTC_DIR."
    )


def compile_ptx(cu_source: str, arch: str = "compute_75") -> bytes:
    dll_dir = find_nvrtc_dir()
    nvrtc_dlls = sorted(dll_dir.glob("nvrtc64_*.dll"))
    nvrtc_dll = next((p for p in nvrtc_dlls if ".alt." not in p.name.lower()), nvrtc_dlls[0])
    builtins_dlls = sorted(dll_dir.glob("nvrtc-builtins64_*.dll"))

    with os.add_dll_directory(str(dll_dir)):
        if builtins_dlls:
            WinDLL(str(builtins_dlls[0]))
        nvrtc = WinDLL(str(nvrtc_dll))

        def check(code: int, step: str) -> None:
            if code != 0:
                raise RuntimeError(f"NVRTC {step} failed with error code {code}")

        prog = c_void_p()
        check(
            nvrtc.nvrtcCreateProgram(
                byref(prog), c_char_p(cu_source.encode("utf-8")), c_char_p(b"cumulus.cu"), 0, None, None
            ),
            "create",
        )
        try:
            opts = [f"--gpu-architecture={arch}".encode("ascii"), b"--use_fast_math", b"--std=c++14"]
            res = nvrtc.nvrtcCompileProgram(prog, c_int(len(opts)), (c_char_p * len(opts))(*opts))
            log_size = c_size_t()
            nvrtc.nvrtcGetProgramLogSize(prog, byref(log_size))
            if log_size.value > 1:
                log_buf = create_string_buffer(log_size.value)
                nvrtc.nvrtcGetProgramLog(prog, log_buf)
                text = log_buf.value.decode("utf-8", errors="replace").strip()
                if text:
                    print(text)
            check(res, "compile")
            ptx_size = c_size_t()
            check(nvrtc.nvrtcGetPTXSize(prog, byref(ptx_size)), "size")
            ptx_buf = create_string_buffer(ptx_size.value)
            check(nvrtc.nvrtcGetPTX(prog, ptx_buf), "ptx")
            return ptx_buf.value
        finally:
            nvrtc.nvrtcDestroyProgram(byref(prog))


def main() -> int:
    check_only = "--check" in sys.argv[1:]
    ptx = compile_ptx(CU_PATH.read_text(encoding="utf-8"))
    ptx_text = ptx.decode("utf-8", errors="ignore")
    missing = [k for k in REQUIRED_KERNELS if f".visible .entry {k}(" not in ptx_text]
    if missing:
        raise RuntimeError(f"Compiled PTX is missing expected kernel entry points: {missing}")

    digest = hashlib.sha256(ptx).hexdigest()
    if check_only:
        disk = PTX_PATH.read_bytes() if PTX_PATH.is_file() else b""
        disk_digest = hashlib.sha256(disk).hexdigest()
        print(f"PTX_CHECK bytes={len(ptx)} sha256={digest} matches_disk={ptx == disk}")
        if ptx != disk:
            print(f"DISK_PTX  bytes={len(disk)} sha256={disk_digest}")
            return 1
        return 0

    PTX_PATH.write_bytes(ptx)
    print(f"PTX_WRITTEN {PTX_PATH} bytes={len(ptx)} sha256={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
