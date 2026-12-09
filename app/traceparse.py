"""Parse the line protocol emitted by sim/tb_sample.v into structured data."""

from __future__ import annotations

import re
from typing import Any

_KV_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(\S+)")
_HEX_FIELDS = {"dd", "ad", "data"}
_STATE_NAMES = {
    0: "IDLE",
    1: "WAIT_DISCARD",
    2: "WAIT_CONV",
    3: "OUT_HOLD",
}


def _parse_kv(tokens: str) -> dict[str, str]:
    return {m.group(1): m.group(2) for m in _KV_RE.finditer(tokens)}


def _num(key: str, raw: str) -> int:
    # The very first clock edge can show simulation 'x' for DUT registers
    # before the synchronous reset's NBA updates settle; their reset value is
    # zero, so normalize unknown tokens to 0.
    if re.fullmatch(r"[xXzZ]+", raw):
        return 0
    if key in _HEX_FIELDS:
        return int(raw, 16)
    return int(raw, 10)


def parse_trace(stdout: str, adc_delay: int, reader_stall: int) -> dict[str, Any]:
    cycles_raw: list[dict[str, Any]] = []
    acks: list[dict[str, int]] = []
    cstarts: list[dict[str, int]] = []
    cdones: list[dict[str, Any]] = []
    delivers: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    meta: dict[str, Any] = {}
    end: dict[str, Any] | None = None

    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("@@"):
            continue

        if line.startswith("@@META"):
            raw_meta = _parse_kv(line[len("@@META"):])
            meta = {}
            for k, v in raw_meta.items():
                try:
                    meta[k] = int(v)
                except ValueError:
                    meta[k] = v  # e.g. scenario=asym
        elif line.startswith("@@CYC"):
            kv = _parse_kv(line[len("@@CYC"):])
            cycles_raw.append({k: _num(k, v) for k, v in kv.items()})
        elif line.startswith("@@ACK"):
            kv = _parse_kv(line[len("@@ACK"):])
            acks.append({"cycle": int(kv["cyc"]), "channel": int(kv["ch"]),
                         "beat": int(kv["n"])})
        elif line.startswith("@@CSTART"):
            kv = _parse_kv(line[len("@@CSTART"):])
            cstarts.append({"seq": int(kv["seq"]), "channel": int(kv["ch"]),
                            "cycle": int(kv["cyc"]), "discarded": bool(int(kv["disc"]))})
        elif line.startswith("@@CDONE"):
            kv = _parse_kv(line[len("@@CDONE"):])
            cdones.append({"seq": int(kv["seq"]), "channel": int(kv["ch"]),
                           "cycle": int(kv["cyc"]), "discarded": bool(int(kv["disc"])),
                           "data": _num("data", kv["data"])})
        elif line.startswith("@@DELIVER"):
            kv = _parse_kv(line[len("@@DELIVER"):])
            delivers.append({"cycle": int(kv["cyc"]), "channel": int(kv["ch"]),
                             "data": int(kv["data"], 16), "beat": int(kv["n"])})
        elif line.startswith("@@CHECK"):
            kv = _parse_kv(line[len("@@CHECK"):])
            checks.append({"name": kv["name"], "pass": int(kv["pass"]) == 1,
                           "detail": kv.get("detail", "")})
        elif line.startswith("@@END"):
            kv = _parse_kv(line[len("@@END"):])
            end = {k: (v if k == "result" else int(v)) for k, v in kv.items()}

    # ---- Human-readable per-cycle rows --------------------------------------
    cycle_trace: list[dict[str, Any]] = []
    for r in cycles_raw:
        h0 = bool(r["v0"] and r["r0"])
        h1 = bool(r["v1"] and r["r1"])
        rd_hs = bool(r["dv"] and r["dr"])
        cycle_trace.append({
            "cycle": r["c"],
            "reset": bool(r["rst"]),
            "fsm_state": r["st"],
            "fsm_state_name": _STATE_NAMES.get(r["st"], "?"),
            "request": [
                {"channel": 0, "valid": bool(r["v0"]), "ready": bool(r["r0"]),
                 "handshake": h0},
                {"channel": 1, "valid": bool(r["v1"]), "ready": bool(r["r1"]),
                 "handshake": h1},
            ],
            "read": {
                "valid": bool(r["dv"]), "ready": bool(r["dr"]),
                "handshake": rd_hs, "channel": r["dc"],
                "data_hex": f"{r['dd']:03X}", "data_dec": r["dd"],
            },
            "adc": {
                "start": bool(r["as"]), "channel": r["ac"],
                "valid": bool(r["av"]),
                "data_hex": f"{r['ad']:03X}", "data_dec": r["ad"],
            },
            "counters": {"acc": [r["a0"], r["a1"]], "served": [r["s0"], r["s1"]],
                         "discard_count": r["dsc"]},
        })

    # ---- Conversion records (join start/done by sequence) -------------------
    done_by_seq = {d["seq"]: d for d in cdones}
    conversions: list[dict[str, Any]] = []
    for s in cstarts:
        d = done_by_seq.get(s["seq"])
        conversions.append({
            "seq": s["seq"],
            "channel": s["channel"],
            "start_cycle": s["cycle"],
            "done_cycle": d["cycle"] if d else None,
            "latency_cycles": (d["cycle"] - s["cycle"]) if d else None,
            "discarded": s["discarded"],
            "data_hex": f"{d['data']:03X}" if d else None,
            "data_dec": d["data"] if d else None,
        })

    # ---- First-request latency per channel (issue -> delivery) --------------
    first_latency: dict[str, Any] = {}
    for ch in (0, 1):
        issue_cycle = next((row["cycle"] for row in cycle_trace
                            if row["request"][ch]["valid"]), None)
        accept = next((a["cycle"] for a in acks if a["channel"] == ch), None)
        deliver = next((d["cycle"] for d in delivers if d["channel"] == ch), None)
        first_latency[f"ch{ch}"] = {
            "channel": ch,
            "request_issue_cycle": issue_cycle,
            "request_accept_cycle": accept,
            "first_delivery_cycle": deliver,
            "latency_issue_to_deliver_cycles":
                (deliver - issue_cycle) if (issue_cycle is not None and deliver is not None) else None,
            "latency_accept_to_deliver_cycles":
                (deliver - accept) if (accept is not None and deliver is not None) else None,
        }

    # ---- Fairness check: per request beat, pair k-th ACK with k-th delivery
    fairness_pairs: list[dict[str, Any]] = []
    fairness_pass = True
    max_other = 0
    for ch in (0, 1):
        ch_acks = [a for a in acks if a["channel"] == ch]
        ch_deliv = [d for d in delivers if d["channel"] == ch]
        other = 1 - ch
        other_deliv_cycles = [d["cycle"] for d in delivers if d["channel"] == other]
        for i, ack in enumerate(ch_acks):
            if i >= len(ch_deliv):
                fairness_pairs.append({"channel": ch, "request_beat": i + 1,
                                      "request_cycle": ack["cycle"],
                                      "delivery_cycle": None,
                                      "other_channel": other,
                                      "other_deliveries_in_interval": None,
                                      "limit": 2, "pass": False})
                fairness_pass = False
                continue
            dcyc = ch_deliv[i]["cycle"]
            count = sum(1 for c in other_deliv_cycles if ack["cycle"] < c <= dcyc)
            max_other = max(max_other, count)
            ok = count <= 2
            fairness_pass = fairness_pass and ok
            fairness_pairs.append({
                "channel": ch, "request_beat": i + 1,
                "request_cycle": ack["cycle"],
                "delivery_cycle": dcyc,
                "other_channel": other,
                "other_deliveries_in_interval": count,
                "limit": 2, "pass": ok,
            })

    # Literal first-request-only view (each channel's first raised request).
    first_fairness: dict[str, Any] = {}
    for ch in (0, 1):
        fl = first_latency[f"ch{ch}"]
        ic, dc = fl["request_issue_cycle"], fl["first_delivery_cycle"]
        other = 1 - ch
        count = (sum(1 for d in delivers if d["channel"] == other and ic < d["cycle"] <= dc)
                 if ic is not None and dc is not None else None)
        first_fairness[f"ch{ch}"] = {"other_channel": other,
                                     "other_deliveries_between_issue_and_first_delivery": count,
                                     "limit": 2, "pass": (count is not None and count <= 2)}

    # ---- Data integrity: delivered words must equal real conversion results -
    real_data_by_ch: dict[int, list[int]] = {0: [], 1: []}
    for c in conversions:
        if not c["discarded"] and c["data_dec"] is not None:
            real_data_by_ch[c["channel"]].append(c["data_dec"])
    data_mismatches: list[dict[str, Any]] = []
    for ch in (0, 1):
        ch_deliv = [d for d in delivers if d["channel"] == ch]
        for i, d in enumerate(ch_deliv):
            expected = real_data_by_ch[ch][i] if i < len(real_data_by_ch[ch]) else None
            if expected != d["data"]:
                data_mismatches.append({"channel": ch, "delivery_beat": i + 1,
                                        "delivered": d["data"], "expected": expected})
    data_integrity_pass = not data_mismatches

    discarded_total = sum(1 for c in conversions if c["discarded"])
    delivered_total = len(delivers)
    tb_all_pass = all(c["pass"] for c in checks) and len(checks) > 0
    end_ok = bool(end and end.get("result") == "OK")

    checks.append({"name": "fairness_bound_other_channel_at_most_2",
                   "pass": fairness_pass,
                   "detail": f"max_other_deliveries={max_other}, pairs={len(fairness_pairs)}"})
    checks.append({"name": "delivery_data_matches_adc_conversion",
                   "pass": data_integrity_pass,
                   "detail": f"mismatches={len(data_mismatches)}"})
    checks.append({"name": "simulation_end_marker_ok",
                   "pass": end_ok, "detail": str(end)})

    return {
        "ok": end_ok and tb_all_pass and fairness_pass and data_integrity_pass,
        "params": {"adc_delay": adc_delay, "reader_stall": reader_stall,
                   "tb_meta": meta},
        "summary": {
            "cycles_total": cycles_raw[-1]["c"] if cycles_raw else 0,
            "requests_accepted": {"ch0": sum(1 for a in acks if a["channel"] == 0),
                                  "ch1": sum(1 for a in acks if a["channel"] == 1)},
            "deliveries": {"ch0": sum(1 for d in delivers if d["channel"] == 0),
                           "ch1": sum(1 for d in delivers if d["channel"] == 1),
                           "total": delivered_total},
            "conversions_total": len(conversions),
            "discarded_total": discarded_total,
            "first_request_latency": first_latency,
            "fairness": {
                "rule": "From a channel's request beat to its paired next "
                        "delivery, the other channel delivers at most 2 samples.",
                "limit": 2,
                "pass": fairness_pass,
                "max_other_deliveries": max_other,
                "first_request_view": first_fairness,
                "per_request_pairs": fairness_pairs,
            },
            "checks": checks,
        },
        "handshakes": {
            "request": acks,
            "read": [{"cycle": d["cycle"], "channel": d["channel"],
                      "data_hex": f"{d['data']:03X}", "data_dec": d["data"],
                      "delivery_beat": d["beat"]} for d in delivers],
        },
        "conversions": conversions,
        "cycle_trace": cycle_trace,
        "tb_checks": [c for c in checks if c["name"].startswith(("ack_", "four_", "no_pending"))],
        "parse_warnings": [] if cycles_raw else ["no @@CYC rows parsed"],
        "stdout_tail": "\n".join(stdout.splitlines()[-12:]),
    }
