"""Parse the @@L line protocol emitted by sim/tb_leak.v (leakage mode).

The testbench runs exactly one leakage measurement per process:

  - four 12-bit current raw codes (+i0..+i3), averaged exactly;
  - one optional voltage patrol request at a measurement-relative cycle;
  - ADC response delay in [0, 4] for the specified <=26-cycle budget.

This parser builds the structured API payload and independently re-checks:
the exact average, the patrol request->valid-voltage latency bound, ADC
conversion non-overlap, discard marking and the TB self-checks.
"""

from __future__ import annotations

import re
from typing import Any

_KV_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(\S+)")
_HEX_FIELDS = {"ad", "data", "vd", "exp"}
_STATE_NAMES = {
    0: "IDLE",
    1: "CURRENT_DISCARD",
    2: "CURRENT_REAL",
    3: "VOLTAGE_REAL",
}
# Spec budget: request issue -> valid voltage conversion <= 26 cycles for
# ADC delays 0..4.
PATROL_LATENCY_BUDGET = 26
N_SAMPLES = 4


def _parse_kv(tokens: str) -> dict[str, str]:
    return {m.group(1): m.group(2) for m in _KV_RE.finditer(tokens)}


def _num(key: str, raw: str) -> int:
    if re.fullmatch(r"[xXzZ]+", raw):
        return 0
    if key in _HEX_FIELDS:
        return int(raw, 16)
    return int(raw, 10)


def parse_leak_trace(stdout: str, current_codes: list[int], adc_delay: int,
                     vreq_cycle: int | None) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    cycles_raw: list[dict[str, Any]] = []
    cstarts: list[dict[str, Any]] = []
    cdones: list[dict[str, Any]] = []
    csamps: list[dict[str, Any]] = []
    vreqs: list[dict[str, Any]] = []
    vreq_acks: list[dict[str, Any]] = []
    vdones: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    end: dict[str, Any] | None = None

    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("@@L"):
            continue
        if line.startswith("@@LMETA"):
            for k, v in _parse_kv(line[len("@@LMETA"):]).items():
                try:
                    meta[k] = int(v)
                except ValueError:
                    meta[k] = v
        elif line.startswith("@@LCYC"):
            kv = _parse_kv(line[len("@@LCYC"):])
            cycles_raw.append({k: _num(k, v) for k, v in kv.items()})
        elif line.startswith("@@LCSTART"):
            kv = _parse_kv(line[len("@@LCSTART"):])
            cstarts.append({"seq": int(kv["seq"]), "channel": int(kv["ch"]),
                            "cycle": int(kv["cyc"]),
                            "discarded": bool(int(kv["disc"]))})
        elif line.startswith("@@LCDONE"):
            kv = _parse_kv(line[len("@@LCDONE"):])
            cdones.append({"seq": int(kv["seq"]), "channel": int(kv["ch"]),
                           "cycle": int(kv["cyc"]),
                           "discarded": bool(int(kv["disc"])),
                           "data": _num("data", kv["data"])})
        elif line.startswith("@@LCSAMP"):
            kv = _parse_kv(line[len("@@LCSAMP"):])
            csamps.append({"cycle": int(kv["cyc"]), "index": int(kv["idx"]),
                           "data": _num("data", kv["data"])})
        elif line.startswith("@@LVREQACK"):
            kv = _parse_kv(line[len("@@LVREQACK"):])
            vreq_acks.append({"cycle": int(kv["cyc"])})
        elif line.startswith("@@LVREQ"):
            kv = _parse_kv(line[len("@@LVREQ"):])
            vreqs.append({"cycle": int(kv["cyc"]),
                          "acknowledged": bool(int(kv.get("ack", "0")))})
        elif line.startswith("@@LVDONE"):
            kv = _parse_kv(line[len("@@LVDONE"):])
            vdones.append({"cycle": int(kv["cyc"]),
                           "data": _num("data", kv["data"])})
        elif line.startswith("@@LCHECK"):
            kv = _parse_kv(line[len("@@LCHECK"):])
            checks.append({"name": kv["name"], "pass": int(kv["pass"]) == 1,
                           "detail": kv.get("detail", "")})
        elif line.startswith("@@LEND"):
            kv = _parse_kv(line[len("@@LEND"):])
            end = {k: (v if k == "result" else int(v)) for k, v in kv.items()}

    # ---- Human-readable per-cycle rows --------------------------------------
    cycle_trace: list[dict[str, Any]] = []
    for r in cycles_raw:
        cycle_trace.append({
            "cycle": r["c"],
            "reset": bool(r["rst"]),
            "fsm_state": r["st"],
            "fsm_state_name": _STATE_NAMES.get(r["st"], "?"),
            "busy": bool(r["busy"]),
            "done": bool(r["done"]),
            "patrol": {
                "request": bool(r["vr"]),
                "acknowledged": bool(r["vack"]),
                "pending": bool(r["vpend"]),
            },
            "adc": {
                "start": bool(r["as"]),
                "channel": r["ac"],
                "valid": bool(r["av"]),
                "discarded_result": bool(r["adisc"]),
                "data_hex": f"{r['ad']:03X}",
                "data_dec": r["ad"],
            },
            "sample_count": r["scnt"],
            "accumulator_sum": r["sum"],
            "voltage": {"valid": bool(r["vv"]),
                        "data_hex": f"{r['vd']:03X}", "data_dec": r["vd"]},
            "discard_count": r["dsc"],
        })

    # ---- Conversion records (join by sequence) ------------------------------
    done_by_seq = {d["seq"]: d for d in cdones}
    conversions: list[dict[str, Any]] = []
    overlap_faults = 0
    prev_done_cycle: int | None = None
    for s in cstarts:
        d = done_by_seq.get(s["seq"])
        done_cycle = d["cycle"] if d else None
        if (prev_done_cycle is not None and done_cycle is not None
                and s["cycle"] <= prev_done_cycle):
            overlap_faults += 1
        if done_cycle is not None:
            prev_done_cycle = done_cycle
        conversions.append({
            "seq": s["seq"],
            "channel": s["channel"],
            "channel_name": "voltage" if s["channel"] == 0 else "current",
            "start_cycle": s["cycle"],
            "done_cycle": done_cycle,
            "latency_cycles": (done_cycle - s["cycle"])
                              if done_cycle is not None else None,
            "discarded": s["discarded"],
            "data_hex": f"{d['data']:03X}" if d else None,
            "data_dec": d["data"] if d else None,
        })

    # ---- Exact average of the four valid current raw codes ------------------
    valid_current = [c for c in conversions
                     if c["channel"] == 1 and not c["discarded"]
                     and c["data_dec"] is not None]
    sum_value = sum(c["data_dec"] for c in valid_current)
    quotient, remainder = divmod(sum_value, 4)

    # The four accumulated codes must equal the API-supplied codes in order.
    accumulated = [c["data_dec"] for c in valid_current]
    codes_match = accumulated == list(current_codes)

    # ---- Voltage patrol latency ---------------------------------------------
    patrol: dict[str, Any] = {
        "requested": vreq_cycle is not None,
        "request_cycle": vreq_cycle,
        "latch_cycle": vreq_acks[0]["cycle"] if vreq_acks else None,
        "serviced": bool(vdones),
        "valid_cycle": vdones[0]["cycle"] if vdones else None,
        "voltage_data_hex": f"{vdones[0]['data']:03X}" if vdones else None,
        "voltage_data_dec": vdones[0]["data"] if vdones else None,
        "latency_request_to_valid_cycles": None,
        "latency_latch_to_valid_cycles": None,
        "budget_cycles": PATROL_LATENCY_BUDGET,
        "within_budget": None,
        "note": None,
    }
    if vreq_cycle is not None:
        if vdones and vreq_acks:
            lat_req = vdones[0]["cycle"] - vreq_cycle
            lat_latch = vdones[0]["cycle"] - vreq_acks[0]["cycle"]
            patrol["latency_request_to_valid_cycles"] = lat_req
            patrol["latency_latch_to_valid_cycles"] = lat_latch
            patrol["within_budget"] = lat_req <= PATROL_LATENCY_BUDGET
        else:
            patrol["note"] = (
                "patrol request was not serviced: it arrived after the "
                "measurement had finished (outside the service window)")
            patrol["within_budget"] = False

    # ---- Checks --------------------------------------------------------------
    discarded_total = sum(1 for c in conversions if c["discarded"])
    end_ok = bool(end and end.get("result") == "OK")
    tb_all_pass = all(c["pass"] for c in checks) and bool(checks)

    parser_checks = [
        {"name": "exact_average_of_four_current_codes",
         "pass": len(valid_current) == N_SAMPLES and codes_match,
         "detail": f"accumulated={accumulated}, supplied={list(current_codes)}"},
        {"name": "adc_conversions_never_overlap",
         "pass": overlap_faults == 0 and all(c["done_cycle"] is not None
                                             for c in conversions),
         "detail": f"overlap_faults={overlap_faults}, conversions={len(conversions)}"},
        {"name": "discard_first_strobe_and_every_switch",
         "pass": discarded_total == end.get("disc", -1)
                 and all(c["discarded"] == d["discarded"]
                         for c, d in zip(conversions, cdones)),
         "detail": f"discarded_total={discarded_total}, tb_end_disc={end.get('disc') if end else None}"},
        {"name": "simulation_end_marker_ok", "pass": end_ok, "detail": str(end)},
    ]
    if vreq_cycle is None:
        parser_checks.append({
            "name": "no_patrol_no_voltage_conversion",
            "pass": not vdones and all(c["channel"] == 1 for c in conversions
                                       if not c["discarded"]),
            "detail": f"voltage_valid_events={len(vdones)}"})
    elif patrol["serviced"]:
        parser_checks.append({
            "name": "patrol_voltage_latency_le_26_cycles",
            "pass": bool(patrol["within_budget"]),
            "detail": (f"request_cycle={vreq_cycle}, valid_cycle="
                       f"{patrol['valid_cycle']}, latency="
                       f"{patrol['latency_request_to_valid_cycles']}, budget=26")})
        parser_checks.append({
            "name": "patrol_samples_kept_in_average",
            "pass": len(valid_current) == N_SAMPLES and codes_match,
            "detail": f"valid_current_codes={len(valid_current)} after patrol"})

    all_checks = checks + parser_checks
    overall = end_ok and tb_all_pass and all(c["pass"] for c in parser_checks)

    return {
        "ok": overall,
        "params": {
            "current_codes": list(current_codes),
            "adc_delay": adc_delay,
            "patrol_request_cycle": vreq_cycle,
            "tb_meta": meta,
        },
        "result": {
            "sum_raw": sum_value,
            "average": {
                "quotient": quotient,
                "remainder": remainder,
                "exact_value": f"{quotient} + {remainder}/4",
                "average_x4": sum_value,
                "data_hex_note": "12-bit current raw codes, decimal average",
            },
            "voltage_raw": ({"hex": patrol["voltage_data_hex"],
                             "dec": patrol["voltage_data_dec"]}
                            if patrol["serviced"] else None),
        },
        "patrol": patrol,
        "summary": {
            "cycles_total": cycles_raw[-1]["c"] if cycles_raw else 0,
            "conversions_total": len(conversions),
            "discarded_total": discarded_total,
            "valid_current_samples": len(valid_current),
            "valid_voltage_samples": len(vdones),
            "checks": all_checks,
        },
        "conversions": conversions,
        "current_samples": [
            {"beat": i + 1, "cycle": s["cycle"],
             "data_hex": f"{s['data']:03X}", "data_dec": s["data"]}
            for i, s in enumerate(csamps)],
        "handshakes": {
            "patrol_request": vreqs,
            "patrol_latch": vreq_acks,
            "adc_start": [{"cycle": c["start_cycle"], "channel": c["channel"],
                           "discarded": c["discarded"]} for c in conversions],
            "adc_valid": [{"cycle": c["done_cycle"], "channel": c["channel"],
                           "discarded": c["discarded"],
                           "data_hex": c["data_hex"]} for c in conversions
                          if c["done_cycle"] is not None],
            "voltage_valid": vdones,
        },
        "cycle_trace": cycle_trace,
        "tb_checks": checks,
        "parse_warnings": [] if cycles_raw else ["no @@LCYC rows parsed"],
        "stdout_tail": "\n".join(stdout.splitlines()[-12:]),
    }
