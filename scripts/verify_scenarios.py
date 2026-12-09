#!/usr/bin/env python3
"""Key-scenario verification for the ADC sampling controller.

Runs, with the SAME runner/parser used by the FastAPI service:

  1. The canonical in-repo sample (sim/tb_sample.v) over a timing matrix of
     (adc_delay, reader_stall), asserting the protocol invariants and the
     <=2 fairness bound for every combination.
  2. The skewed asymmetric corner (sim/tb_asym.v): ch0 x4 then ch1 x2.
  3. The Yosys latch check (scripts/synth_check.sh).

Writes machine-readable results to reports/scenario_results.json and a
human-readable table to reports/verification_report.md.

Run:  python3 scripts/verify_scenarios.py
(Only the Python standard library is required.)
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from app.sim_runner import _tool_env, find_tool, run_sample  # noqa: E402
from app.traceparse import parse_trace  # noqa: E402

REPORTS = REPO_ROOT / "reports"
BUILD = REPO_ROOT / "build" / "verify"

# (label, adc_delay, reader_stall)
MATRIX = [
    ("default", 4, 2),
    ("fast_zero", 0, 0),
    ("delay1_stall0", 1, 0),
    ("small", 3, 1),
    ("medium", 10, 5),
    ("long", 50, 20),
    ("very_long", 100, 100),
]


def check(cond: bool, msg: str, failures: list[str]) -> bool:
    print(("  PASS " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)
    return cond


def run_asym() -> dict:
    """Compile and run tb_asym.v, return parsed result."""
    BUILD.mkdir(parents=True, exist_ok=True)
    iverilog = find_tool("iverilog")
    vvp = find_tool("vvp")
    vvp_path = BUILD / "asym.vvp"
    cmd_c = [iverilog, "-g2012", "-Wall", "-o", str(vvp_path),
             str(REPO_ROOT / "rtl" / "adc_sample_ctrl.v"),
             str(REPO_ROOT / "sim" / "adc_model.v"),
             str(REPO_ROOT / "sim" / "tb_asym.v")]
    cp = subprocess.run(cmd_c, capture_output=True, text=True, env=_tool_env(), timeout=60)
    if cp.returncode != 0:
        raise RuntimeError(f"asym compile failed:\n{cp.stderr}")
    cmd_r = [vvp, str(vvp_path), "+adc_delay=4", "+reader_stall=2"]
    rp = subprocess.run(cmd_r, capture_output=True, text=True, env=_tool_env(), timeout=120)
    if "@@END result=OK" not in rp.stdout:
        raise RuntimeError(f"asym run did not end OK:\n{rp.stdout[-2000:]}\n{rp.stderr}")
    return parse_trace(rp.stdout, 4, 2)


def run_yosys_check() -> dict:
    script = REPO_ROOT / "scripts" / "synth_check.sh"
    cp = subprocess.run(["bash", str(script)], capture_output=True, text=True,
                         cwd=str(REPO_ROOT), timeout=300)
    log = (REPORTS / "yosys_synth.log").read_text(encoding="utf-8", errors="replace") if (REPORTS / "yosys_synth.log").exists() else ""
    return {
        "rc": cp.returncode,
        "pass": cp.returncode == 0 and "RESULT: PASS" in cp.stdout,
        "stdout_tail": "\n".join(cp.stdout.splitlines()[-6:]),
        "latch_free": ("no $latch / $_DLATCH_* cells" in cp.stdout),
        "check_problems_zero": "Found and reported 0 problems." in log,
    }


def main() -> int:
    REPORTS.mkdir(exist_ok=True)
    failures: list[str] = []
    started = datetime.now(timezone.utc).isoformat()
    matrix_results: list[dict] = []

    print("=" * 78)
    print("Scenario 1: canonical sample across timing matrix")
    print("=" * 78)
    default_full = None
    for label, d, s in MATRIX:
        print(f"\n[{label}] adc_delay={d} reader_stall={s}")
        t0 = time.monotonic()
        r = run_sample(d, s)
        dt = time.monotonic() - t0
        sm = r["summary"]
        if label == "default":
            default_full = r

        check(r["ok"], f"runner reports ok (elapsed {dt:.2f}s)", failures)
        check(sm["discarded_total"] == 4,
              f"total discarded == 4 (got {sm['discarded_total']})", failures)
        check(sm["deliveries"] == {"ch0": 2, "ch1": 2, "total": 4},
              f"deliveries 2/2 (got {sm['deliveries']})", failures)
        check(sm["requests_accepted"] == {"ch0": 2, "ch1": 2},
              f"accepted 2/2 (got {sm['requests_accepted']})", failures)
        check(sm["fairness"]["pass"] and sm["fairness"]["max_other_deliveries"] == 2,
              f"fairness <=2 with max={sm['fairness']['max_other_deliveries']}", failures)
        check(all(c["pass"] for c in sm["checks"]),
              f"all {len(sm['checks'])} parsed/TB checks pass", failures)
        lat = {k: v["latency_issue_to_deliver_cycles"] for k, v in
               sm["first_request_latency"].items()}
        check(all(isinstance(v, int) and v > 0 for v in lat.values()),
              f"first-request issue->delivery cycles positive: {lat}", failures)
        if label == "default":
            check(lat == {"ch0": 17, "ch1": 34},
                  f"default timing latencies exactly ch0=17 ch1=34 (got {lat})",
                  failures)
        check(sm["cycles_total"] > 0, f"trace cycles={sm['cycles_total']}", failures)

        matrix_results.append({
            "label": label, "adc_delay": d, "reader_stall": s,
            "ok": r["ok"], "cycles_total": sm["cycles_total"],
            "discarded_total": sm["discarded_total"],
            "deliveries": sm["deliveries"],
            "first_latency_cycles": lat,
            "fairness_max_other": sm["fairness"]["max_other_deliveries"],
            "fairness_pass": sm["fairness"]["pass"],
            "all_checks_pass": all(c["pass"] for c in sm["checks"]),
            "elapsed_sec": r["toolchain"]["elapsed_sec"],
        })

    # Monotonic scaling sanity: extreme timing must take more cycles than fast.
    fast = next(m for m in matrix_results if m["label"] == "fast_zero")
    very = next(m for m in matrix_results if m["label"] == "very_long")
    check(very["cycles_total"] > fast["cycles_total"],
          f"long timing ({very['cycles_total']} cyc) slower than fast "
          f"({fast['cycles_total']} cyc)", failures)

    print("\n" + "=" * 78)
    print("Scenario 2: asymmetric skewed traffic (ch0 x4, ch1 x2 after ch0 d1)")
    print("=" * 78)
    asym = run_asym()
    asm = asym["summary"]
    check(asym["ok"], "asym run ok", failures)
    check(asm["discarded_total"] == 5,
          f"asym discarded == 5 (got {asm['discarded_total']})", failures)
    check(asm["deliveries"] == {"ch0": 4, "ch1": 2, "total": 6},
          f"asym deliveries 4/2 (got {asm['deliveries']})", failures)
    check(asm["requests_accepted"] == {"ch0": 4, "ch1": 2},
          f"asym accepted 4/2 (got {asm['requests_accepted']})", failures)
    check(asm["fairness"]["pass"] and asm["fairness"]["max_other_deliveries"] == 2,
          f"asym fairness max={asm['fairness']['max_other_deliveries']} pass", failures)
    check(all(c["pass"] for c in asm["checks"]),
          f"asym all checks pass: {[c['name'] for c in asm['checks'] if not c['pass']]}",
          failures)
    asym_summary = {k: asm[k] for k in ("cycles_total", "discarded_total",
                                        "deliveries", "requests_accepted", "checks")}
    asym_summary["fairness"] = asm["fairness"]

    print("\n" + "=" * 78)
    print("Scenario 3: Yosys synthesis latch check")
    print("=" * 78)
    yosys_res = run_yosys_check()
    check(yosys_res["pass"], f"synth_check.sh rc=0 latch-free ({yosys_res['stdout_tail'][-1]})",
          failures)

    # ---- Persist artifacts --------------------------------------------------
    if default_full is not None:
        (REPORTS / "sample_default_response.json").write_text(
            json.dumps(default_full, ensure_ascii=False, indent=2), encoding="utf-8")
    (REPORTS / "asym_result.json").write_text(
        json.dumps({"summary": asym_summary,
                    "conversions": asym["conversions"],
                    "handshakes": asym["handshakes"]}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    payload = {
        "started_utc": started,
        "finished_utc": datetime.now(timezone.utc).isoformat(),
        "matrix": matrix_results,
        "asymmetric": asym_summary,
        "yosys": yosys_res,
        "failures": failures,
        "overall_pass": not failures,
    }
    (REPORTS / "scenario_results.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- Markdown report ----------------------------------------------------
    lines = [
        "# 关键场景实测结果（scripts/verify_scenarios.py 生成）",
        "",
        f"运行时间（UTC）：{payload['finished_utc']}",
        "",
        "## 1. 随仓样例参数矩阵（两路各请求两笔）",
        "",
        "| 场景 | adc_delay | reader_stall | 总拍数 | 弃样 | 交付 ch0/ch1 | "
        "ch0 首笔提出→交付 | ch1 首笔提出→交付 | 公平性最大他路交付 | 全部检查 |",
        "|---|---:|---:|---:|---:|---|---:|---:|---:|:---:|",
    ]
    for m in matrix_results:
        lat = m["first_latency_cycles"]
        lines.append(
            f"| {m['label']} | {m['adc_delay']} | {m['reader_stall']} | "
            f"{m['cycles_total']} | {m['discarded_total']} | "
            f"{m['deliveries']['ch0']}/{m['deliveries']['ch1']} | "
            f"{lat['ch0']} | {lat['ch1']} | {m['fairness_max_other']} | "
            f"{'PASS' if m['all_checks_pass'] and m['fairness_pass'] else 'FAIL'} |"
        )
    lines += [
        "",
        "## 2. 非对称压测（ch0 连续 4 笔，ch1 在 ch0 首笔交付后请求 2 笔）",
        "",
        f"- 总拍数：{asym_summary['cycles_total']}",
        f"- 弃样总数：{asym_summary['discarded_total']}（首次选通 1 + 换路 4；"
        "ch0 连续同路的第 2 笔不产生弃样）",
        f"- 交付：ch0={asym_summary['deliveries']['ch0']}，"
        f"ch1={asym_summary['deliveries']['ch1']}",
        f"- 公平性：pass={asym_summary['fairness']['pass']}，"
        f"最大他路交付数={asym_summary['fairness']['max_other_deliveries']}（上限 2）",
        "",
        "## 3. Yosys 综合与锁存器检查",
        "",
        f"- `scripts/synth_check.sh` 退出码：{yosys_res['rc']}",
        f"- 无 `$latch`/`$_DLATCH_*` 单元：{yosys_res['latch_free']}",
        f"- `check` 报告问题数为 0：{yosys_res['check_problems_zero']}",
        f"- 综合网表：`reports/adc_sample_ctrl_synth.v`，日志：`reports/yosys_synth.log`",
        "",
        "## 结论",
        "",
        f"**overall_pass = {payload['overall_pass']}**",
    ]
    if failures:
        lines += ["", "### 失败项", ""] + [f"- {f}" for f in failures]
    (REPORTS / "verification_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n" + "=" * 78)
    if failures:
        print(f"VERIFICATION FAILED: {len(failures)} issue(s)")
        for f in failures:
            print(" -", f)
        return 1
    print("ALL KEY SCENARIOS PASSED")
    print("Artifacts: reports/scenario_results.json, reports/verification_report.md,")
    print("           reports/sample_default_response.json, reports/asym_result.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
