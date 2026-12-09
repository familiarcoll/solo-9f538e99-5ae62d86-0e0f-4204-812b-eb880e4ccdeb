#!/usr/bin/env python3
"""Leakage-mode verification: exact four-code average + patrol timing.

Uses the SAME runner/parser behind the POST /api/leak/run endpoint
(app.leak_sim_runner.run_leak_measurement) and asserts:

  1. For every ADC delay in [0, 4] and every measurement-relative patrol
     request cycle (1..SWEEP_MAX), a serviced patrol produces a valid
     voltage conversion with request->valid latency <= 26 cycles (the
     specification budget), and the four current samples still average
     exactly (quotient + remainder/4).
  2. ADC conversions never overlap; discard markings are internally
     consistent (first strobe always discarded; 1 or 2 discards per
     measurement depending on the patrol insertion point).
  3. Boundary data: all-zero, all-4095, non-divisible-by-4 sums and a set
     of randomized code vectors.
  4. A request issued after the measurement has finished is reported as
     unserviced (never silently dropped or mis-marked).
  5. Yosys synthesis of leak_measure_ctrl is latch-free.

Writes reports/leak_scenario_results.json and
reports/leak_verification_report.md.  Stdlib only (plus the app package).

Run:  python3 scripts/verify_leak_scenarios.py
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from app.leak_sim_runner import run_leak_measurement  # noqa: E402

REPORTS = REPO_ROOT / "reports"
DELAYS = range(0, 5)
SWEEP_MAX = 60          # covers the full service window for delays 0..4
BUDGET = 26
FIXED_CODES = [100, 200, 300, 400]


def check(cond: bool, msg: str, failures: list[str]) -> bool:
    print(("  PASS " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)
    return cond


def assert_average(r: dict, codes: list[int], failures: list[str], tag: str) -> None:
    s = sum(codes)
    q, rem = divmod(s, 4)
    avg = r["result"]["average"]
    got = [c["data_dec"] for c in r["current_samples"]]
    check(r["result"]["sum_raw"] == s, f"[{tag}] sum_raw == {s}", failures)
    check(avg["quotient"] == q and avg["remainder"] == rem,
          f"[{tag}] exact average {q} + {rem}/4", failures)
    check(got == codes, f"[{tag}] accumulated codes preserve order {codes}", failures)
    check(len(r["current_samples"]) == 4,
          f"[{tag}] exactly four valid current samples", failures)


def assert_no_overlap(r: dict, failures: list[str], tag: str) -> None:
    conv = r["conversions"]
    ok = all(conv[i]["start_cycle"] > conv[i - 1]["done_cycle"]
             for i in range(1, len(conv))) and all(
        c["done_cycle"] is not None for c in conv)
    check(ok, f"[{tag}] no overlapping ADC conversions ({len(conv)} conversions)",
          failures)


def run_yosys_check() -> dict:
    script = REPO_ROOT / "scripts" / "synth_check.sh"
    cp = subprocess.run(["bash", str(script)], capture_output=True, text=True,
                        cwd=str(REPO_ROOT), timeout=300)
    log = REPORTS / "leak_yosys_synth.log"
    text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    return {
        "rc": cp.returncode,
        "pass": cp.returncode == 0 and "RESULT: PASS" in cp.stdout,
        "latch_free": "$_DLATCH" not in text and "$latch " not in text,
        "check_problems_zero": "Found and reported 0 problems." in text,
    }


def main() -> int:
    REPORTS.mkdir(exist_ok=True)
    failures: list[str] = []
    started = datetime.now(timezone.utc).isoformat()
    sweep_rows: list[dict] = []

    print("=" * 78)
    print("Scenario 1: patrol sweep across ADC delays 0..4 and request cycles")
    print("=" * 78)
    global_worst = 0
    for d in DELAYS:
        worst_lat = 0
        worst_at = None
        serviced = 0
        first_unserviced = None
        for vc in range(1, SWEEP_MAX + 1):
            r = run_leak_measurement(FIXED_CODES, d, vc)
            p = r["patrol"]
            if p["serviced"]:
                serviced += 1
                lat = p["latency_request_to_valid_cycles"]
                worst_lat = max(worst_lat, lat)
                worst_at = vc if lat == worst_lat else worst_at
                check(p["within_budget"],
                      f"d={d} vc={vc}: latency {lat} <= {BUDGET}", failures)
                assert_average(r, FIXED_CODES, failures, f"d={d} vc={vc}")
                assert_no_overlap(r, failures, f"d={d} vc={vc}")
                check(r["summary"]["discarded_total"] in (1, 2),
                      f"d={d} vc={vc}: discard count 1 or 2 "
                      f"(got {r['summary']['discarded_total']})", failures)
                check(r["ok"], f"d={d} vc={vc}: runner ok", failures)
            elif first_unserviced is None:
                first_unserviced = vc
        global_worst = max(global_worst, worst_lat)
        print(f"[delay={d}] serviced requests={serviced}, worst latency="
              f"{worst_lat} (at request cycle {worst_at}), "
              f"first unserviced cycle={first_unserviced}")
        sweep_rows.append({"adc_delay": d, "serviced_requests": serviced,
                           "worst_latency_cycles": worst_lat,
                           "worst_latency_request_cycle": worst_at,
                           "first_unserviced_cycle": first_unserviced,
                           "budget": BUDGET,
                           "within_budget": worst_lat <= BUDGET})

    check(global_worst <= BUDGET,
          f"global worst patrol latency {global_worst} <= budget {BUDGET}",
          failures)

    print("\n" + "=" * 78)
    print("Scenario 2: no-patrol runs across delays 0..4")
    print("=" * 78)
    for d in DELAYS:
        r = run_leak_measurement(FIXED_CODES, d, None)
        assert_average(r, FIXED_CODES, failures, f"no-patrol d={d}")
        check(r["summary"]["discarded_total"] == 1,
              f"[no-patrol d={d}] exactly one discard (first strobe)", failures)
        check(r["patrol"]["serviced"] is False and r["patrol"]["voltage_data_dec"] is None,
              f"[no-patrol d={d}] no voltage conversion", failures)
        assert_no_overlap(r, failures, f"no-patrol d={d}")
        check(r["ok"], f"[no-patrol d={d}] runner ok", failures)

    print("\n" + "=" * 78)
    print("Scenario 3: boundary and randomized current codes")
    print("=" * 78)
    boundary = [
        ([0, 0, 0, 0], 0, None),
        ([4095, 4095, 4095, 4095], 4, 10),
        ([4095, 4095, 4095, 4094], 4, None),
        ([1, 2, 3, 4], 2, 7),
        ([4095, 0, 4095, 0], 1, 3),
        ([1, 1, 1, 2], 3, None),       # sum 5 -> q1 r1
    ]
    rng = random.Random(20261209)
    for _ in range(20):
        boundary.append(([rng.randrange(4096) for _ in range(4)],
                         rng.randrange(5),
                         rng.choice([None, rng.randrange(1, 26)])))
    for codes, d, vc in boundary:
        r = run_leak_measurement(codes, d, vc)
        tag = f"boundary d={d} vc={vc}"
        assert_average(r, codes, failures, tag)
        assert_no_overlap(r, failures, tag)
        if vc is not None and r["patrol"]["serviced"]:
            check(r["patrol"]["within_budget"], f"[{tag}] patrol within budget",
                  failures)

    print("\n" + "=" * 78)
    print("Scenario 4: late patrol request is marked unserviced, not dropped")
    print("=" * 78)
    # delay=4 measurement ends at cycle 37 without a patrol; cycle 50 is late.
    late = run_leak_measurement(FIXED_CODES, 4, 50)
    check(late["patrol"]["requested"] and not late["patrol"]["serviced"],
          "late patrol reported as unserviced", failures)
    check(late["patrol"]["note"] is not None and "not serviced" in late["patrol"]["note"],
          "unserviced patrol carries an explanatory note", failures)
    assert_average(late, FIXED_CODES, failures, "late-patrol")
    check(late["summary"]["valid_voltage_samples"] == 0,
          "no voltage conversion for an unserviced patrol", failures)

    print("\n" + "=" * 78)
    print("Scenario 5: Yosys synthesis latch check (leak_measure_ctrl)")
    print("=" * 78)
    yosys_res = run_yosys_check()
    check(yosys_res["pass"], f"synth latch-free rc={yosys_res['rc']}", failures)
    check(yosys_res["check_problems_zero"], "Yosys check reports 0 problems", failures)

    payload = {
        "started_utc": started,
        "finished_utc": datetime.now(timezone.utc).isoformat(),
        "budget_cycles": BUDGET,
        "global_worst_latency_cycles": global_worst,
        "sweep": sweep_rows,
        "yosys": yosys_res,
        "failures": failures,
        "overall_pass": not failures,
    }
    (REPORTS / "leak_scenario_results.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# 漏电测量模式实测结果（scripts/verify_leak_scenarios.py 生成）",
        "",
        f"运行时间（UTC）：{payload['finished_utc']}",
        "",
        "## 1. 巡检请求拍扫描（adc_delay 0..4 × 请求拍 1..60）",
        "",
        "| adc_delay | 已服务巡检数 | 最坏 请求→有效电压（拍） | 出现于请求拍 | "
        "首个未受理拍 | 预算 26 |",
        "|---:|---:|---:|---:|---:|:---:|",
    ]
    for row in sweep_rows:
        lines.append(
            f"| {row['adc_delay']} | {row['serviced_requests']} | "
            f"{row['worst_latency_cycles']} | {row['worst_latency_request_cycle']} | "
            f"{row['first_unserviced_cycle']} | "
            f"{'PASS' if row['within_budget'] else 'FAIL'} |")
    lines += [
        "",
        f"**全局最坏巡检延迟：{global_worst} 拍（预算 {BUDGET} 拍）**",
        "",
        "## 2. 不变量",
        "",
        "- 每次测量恰好累积 4 笔有效电流原码，顺序与 API 输入一致；",
        "- 均值为精确值 floor(sum/4) + (sum mod 4)/4；",
        "- ADC 转换无重叠；弃样数为 1（无巡检/末段插入）或 2（巡检后回切换路）；",
        "- 巡检插入不改变已累积电流样本，sum 在所有场景下恒定；",
        "- 晚于测量结束的巡检请求标注为 unserviced 且不产生电压转换。",
        "",
        "## 3. Yosys 综合",
        "",
        f"- 锁存器检查通过：{yosys_res['pass']}",
        f"- check 问题数为 0：{yosys_res['check_problems_zero']}",
        "- 网表：`reports/leak_measure_ctrl_synth.v`，日志：`reports/leak_yosys_synth.log`",
        "",
        "## 结论",
        "",
        f"**overall_pass = {payload['overall_pass']}**",
    ]
    if failures:
        lines += ["", "### 失败项", ""] + [f"- {f}" for f in failures]
    (REPORTS / "leak_verification_report.md").write_text(
        "\n".join(lines) + "\n", encoding="utf-8")

    print("\n" + "=" * 78)
    if failures:
        print(f"LEAK VERIFICATION FAILED: {len(failures)} issue(s)")
        for f in failures[:20]:
            print(" -", f)
        return 1
    print("ALL LEAKAGE SCENARIOS PASSED")
    print("Artifacts: reports/leak_scenario_results.json, "
          "reports/leak_verification_report.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
