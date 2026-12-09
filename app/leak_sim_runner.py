"""Compile and run the leakage-mode testbench with Icarus Verilog.

Shares the tool resolution/relocation logic with the original sample runner
but compiles sim/tb_leak.v against rtl/leak_measure_ctrl.v and the
leakage-specific ADC model.  The API layer and the offline verification
script call :func:`run_leak_measurement` so both use the same path.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from .leak_traceparse import parse_leak_trace
from .sim_runner import SimCompileError, SimTimeoutError, SimToolError, find_tool

REPO_ROOT = Path(__file__).resolve().parents[1]
LEAK_RTL = REPO_ROOT / "rtl" / "leak_measure_ctrl.v"
LEAK_ADC = REPO_ROOT / "sim" / "leak_adc_model.v"
LEAK_TB = REPO_ROOT / "sim" / "tb_leak.v"
LEAK_SOURCE_FILES = [LEAK_RTL, LEAK_ADC, LEAK_TB]


def run_leak_measurement(current_codes: list[int], adc_delay: int,
                         vreq_cycle: int | None, timeout_sec: int = 120,
                         keep_workdir: bool = False) -> dict[str, Any]:
    """Compile tb_leak with the supplied parameters and return the parsed run.

    ``vreq_cycle=None`` (or 0 on the plusarg layer) disables the single
    voltage patrol.
    """
    if len(current_codes) != 4 or any(not (0 <= c <= 0xFFF) for c in current_codes):
        raise SimToolError("current_codes must be four values in [0, 4095]")

    for src in LEAK_SOURCE_FILES:
        if not src.exists():
            raise SimToolError(f"missing source file: {src}")

    iverilog = find_tool("iverilog")
    vvp = find_tool("vvp")

    workdir = Path(tempfile.mkdtemp(prefix="leak_", dir=str(REPO_ROOT / "build")
                                    if (REPO_ROOT / "build").is_dir() else None))
    vvp_path = workdir / "leak.vvp"

    compile_cmd = [iverilog, "-g2012", "-Wall", "-o", str(vvp_path),
                   *[str(p) for p in LEAK_SOURCE_FILES]]
    started = time.monotonic()
    try:
        cp = subprocess.run(compile_cmd, capture_output=True, text=True,
                            timeout=60, env=_leak_tool_env())
    except subprocess.TimeoutExpired as exc:
        raise SimTimeoutError("iverilog compile timed out") from exc

    if cp.returncode != 0 or not vvp_path.exists():
        raise SimCompileError(compile_cmd, cp.stderr, cp.stdout)

    run_cmd = [vvp, str(vvp_path), f"+adc_delay={int(adc_delay)}",
               f"+vreq_cycle={int(vreq_cycle or 0)}",
               *[f"+i{k}={int(v)}" for k, v in enumerate(current_codes)]]
    try:
        rp = subprocess.run(run_cmd, capture_output=True, text=True,
                            timeout=timeout_sec, env=_leak_tool_env())
    except subprocess.TimeoutExpired as exc:
        raise SimTimeoutError(f"vvp run timed out after {timeout_sec}s") from exc

    elapsed = time.monotonic() - started
    result = parse_leak_trace(rp.stdout, list(current_codes), int(adc_delay),
                              None if not vreq_cycle else int(vreq_cycle))
    result["toolchain"] = {
        "iverilog": _version(iverilog),
        "vvp": _version(vvp),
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


def _leak_tool_env() -> dict[str, str]:
    """Environment for the relocated bootstrap toolchain.

    The extracted Debian iverilog package under .tools/eda derives its module
    directory from /proc/self/exe as ``<usr>/../x86_64-linux-gnu/ivl``; the
    FHS-shaped prefix .tools/ivlroot (binaries copied, ivl dir symlinked)
    therefore has to precede .tools/eda on PATH.  Falls back harmlessly when
    the directories do not exist (system packages / Docker image).
    """
    from .sim_runner import _tool_env

    env = _tool_env()
    extra_path: list[str] = []
    ivlroot_bin = REPO_ROOT / ".tools" / "ivlroot" / "usr" / "bin"
    if ivlroot_bin.is_dir():
        extra_path.append(str(ivlroot_bin))
    if extra_path:
        env["PATH"] = ":".join(extra_path + [env.get("PATH", "")])
    return env


def _version(exe: str) -> str:
    try:
        cp = subprocess.run([exe, "-V"], capture_output=True, text=True,
                            timeout=15, env=_leak_tool_env())
        text = (cp.stdout or cp.stderr).strip().splitlines()
        return text[0] if text else "unknown"
    except Exception as exc:  # pragma: no cover - environment dependent
        return f"unavailable ({exc})"
