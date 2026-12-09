"""Compile the in-repo sample with Icarus Verilog and run it with vvp.

The FastAPI layer calls :func:`run_sample`; the offline scenario script
(scripts/verify_scenarios.py) imports it too, so the API and the delivered
verification use exactly the same execution/parsing path.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from .traceparse import parse_trace

REPO_ROOT = Path(__file__).resolve().parents[1]
RTL_TOP = REPO_ROOT / "rtl" / "adc_sample_ctrl.v"
ADC_MODEL = REPO_ROOT / "sim" / "adc_model.v"
TB_SAMPLE = REPO_ROOT / "sim" / "tb_sample.v"
SOURCE_FILES = [RTL_TOP, ADC_MODEL, TB_SAMPLE]

# Local, user-local toolchain prefix used when the environment has no
# system-wide iverilog/yosys (the sandbox where this repo was built).  In the
# Docker image the tools are installed into /usr/bin and PATH lookup wins.
_LOCAL_EDA_BIN = REPO_ROOT / ".tools" / "eda" / "usr" / "bin"

_TOOL_VERSION_CACHE: dict[str, str] = {}


class SimToolError(RuntimeError):
    """Base class for simulation execution failures."""


class SimCompileError(SimToolError):
    def __init__(self, cmd: list[str], stderr: str, stdout: str = ""):
        self.cmd = cmd
        self.stderr = stderr
        self.stdout = stdout
        super().__init__(f"iverilog compile failed: {stderr.strip()[:500]}")


class SimTimeoutError(SimToolError):
    pass


def find_tool(name: str) -> str:
    """Resolve an EDA binary: env override -> PATH -> local bootstrap prefix."""
    env_key = f"{name.upper().replace('-', '_')}_BIN"
    env_path = os.environ.get(env_key)
    if env_path and Path(env_path).exists():
        return env_path
    found = shutil.which(name)
    if found:
        return found
    local = _LOCAL_EDA_BIN / name
    if local.exists():
        return str(local)
    # Last resort: return the bare name and let subprocess raise a clear error.
    return name


def tool_version(name: str, args: list[str] | None = None) -> str:
    if name in _TOOL_VERSION_CACHE:
        return _TOOL_VERSION_CACHE[name]
    exe = find_tool(name)
    try:
        cp = subprocess.run([exe, *(args or ["-V"])], capture_output=True,
                             text=True, timeout=15)
        text = (cp.stdout or cp.stderr).strip().splitlines()
        version = text[0] if text else "unknown"
    except Exception as exc:  # pragma: no cover - environment dependent
        version = f"unavailable ({exc})"
    _TOOL_VERSION_CACHE[name] = version
    return version


def _tool_env() -> dict[str, str]:
    env = os.environ.copy()
    # If we are using the relocated local prefix, make its helper libraries
    # discoverable (harmless when the prefix does not exist).
    lib_dirs = [
        str(REPO_ROOT / ".tools" / "eda" / "usr" / "lib" / "x86_64-linux-gnu"),
        str(REPO_ROOT / ".tools" / "eda" / "usr" / "lib"),
    ]
    existing = [p for p in lib_dirs if Path(p).is_dir()]
    if existing:
        env["LD_LIBRARY_PATH"] = ":".join(existing) + ":" + env.get("LD_LIBRARY_PATH", "")
    return env


def run_sample(adc_delay: int, reader_stall: int, timeout_sec: int = 120,
               keep_workdir: bool = False) -> dict[str, Any]:
    """Compile and run tb_sample with the given parameters; return parsed result."""
    for src in SOURCE_FILES:
        if not src.exists():
            raise SimToolError(f"missing source file: {src}")

    iverilog = find_tool("iverilog")
    vvp = find_tool("vvp")

    workdir = Path(tempfile.mkdtemp(prefix="adc_sample_", dir=str(REPO_ROOT / "build")
                                    if (REPO_ROOT / "build").is_dir() else None))
    vvp_path = workdir / "sample.vvp"

    compile_cmd = [iverilog, "-g2012", "-Wall", "-o", str(vvp_path),
                   *[str(p) for p in SOURCE_FILES]]
    started = time.monotonic()
    try:
        cp = subprocess.run(compile_cmd, capture_output=True, text=True,
                            timeout=60, env=_tool_env())
    except subprocess.TimeoutExpired as exc:
        raise SimTimeoutError("iverilog compile timed out") from exc

    if cp.returncode != 0 or not vvp_path.exists():
        raise SimCompileError(compile_cmd, cp.stderr, cp.stdout)

    run_cmd = [vvp, str(vvp_path),
               f"+adc_delay={int(adc_delay)}",
               f"+reader_stall={int(reader_stall)}"]
    try:
        rp = subprocess.run(run_cmd, capture_output=True, text=True,
                            timeout=timeout_sec, env=_tool_env())
    except subprocess.TimeoutExpired as exc:
        raise SimTimeoutError(f"vvp run timed out after {timeout_sec}s") from exc

    elapsed = time.monotonic() - started
    result = parse_trace(rp.stdout, int(adc_delay), int(reader_stall))
    result["toolchain"] = {
        "iverilog": tool_version("iverilog", ["-V"]),
        "vvp": tool_version("vvp", ["-V"]),
        "compile_command": " ".join(compile_cmd),
        "run_command": " ".join(run_cmd),
        "compile_warnings": cp.stderr.strip(),
        "run_stderr": rp.stderr.strip(),
        "returncode": rp.returncode,
        "elapsed_sec": round(elapsed, 3),
        "workdir": str(workdir) if keep_workdir else None,
    }
    if not keep_workdir:
        shutil.rmtree(workdir, ignore_errors=True)
    return result
