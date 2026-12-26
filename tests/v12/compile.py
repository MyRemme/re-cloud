"""Compatibility wrapper that delegates to tools/compile_ptx.py."""
from pathlib import Path
import runpy

runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "compile_ptx.py"), run_name="__main__")
