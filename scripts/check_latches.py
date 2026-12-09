#!/usr/bin/env python3
"""Evaluate a Yosys synthesis log for unexpected inferred latches.

Exits 0 when the log shows a successful run with no latch cells and no
"latch inferred" warnings; exits 1 otherwise.  Stdlib only.

Usage: python3 scripts/check_latches.py reports/yosys_synth.log
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# Cell names emitted by Yosys stat for level-sensitive storage.
LATCH_CELL_RE = re.compile(r"^\s*(\$latch(?:\$[^\s]*)?|\$_DLATCH_[A-Z0-9_]*)\s+(\d+)\s*$",
                           re.MULTILINE)
# Yosys warns (or notes) when an always block infers a latch.  The clean
# design produces "No latch inferred for signal ..." lines, which are safe.
LATCH_WARN_RE = re.compile(r"latch\s+inferred", re.IGNORECASE)
NO_LATCH_RE = re.compile(r"no\s+latch\s+inferred", re.IGNORECASE)
ERROR_RE = re.compile(r"^ERROR:", re.MULTILINE)


def main(log_path: str) -> int:
    text = Path(log_path).read_text(encoding="utf-8", errors="replace")

    # Cell statistics are printed both by `synth` internally and by the
    # explicit `stat` command; analyze only the final statistics block so
    # counts are not doubled.
    stat_blocks = text.rsplit("Printing statistics.", 1)
    stat_text = stat_blocks[-1] if len(stat_blocks) == 2 else text

    errors = ERROR_RE.findall(text)
    latch_cells = [(m.group(1), int(m.group(2))) for m in LATCH_CELL_RE.finditer(stat_text)]
    latch_cell_count = sum(n for _, n in latch_cells)

    warnings = []
    for line in text.splitlines():
        if LATCH_WARN_RE.search(line) and not NO_LATCH_RE.search(line):
            warnings.append(line.strip())

    print("== Yosys latch check ==")
    if errors:
        print(f"[FAIL] Yosys reported {len(errors)} ERROR line(s):")
        for e in errors[:10]:
            print("   ", e)
    if latch_cells:
        print(f"[FAIL] {latch_cell_count} latch cell(s) in netlist statistics:")
        for name, n in latch_cells:
            print(f"    {name}: {n}")
    else:
        print("[PASS] no $latch / $_DLATCH_* cells in stat output")
    if warnings:
        print(f"[FAIL] {len(warnings)} latch-inferred message(s):")
        for w in warnings[:20]:
            print("   ", w)
    else:
        print("[PASS] no 'latch inferred' warnings "
              f"({len(NO_LATCH_RE.findall(text))} 'No latch inferred' notes)")

    # Also confirm the design's flip-flops are edge-sensitive SDFF cells.
    dff = re.findall(r"^\s*(\$_?SDFF\w*|\$_DFF\w*|\$dff)\s+(\d+)\s*$",
                     stat_text, re.MULTILINE)
    dff_count = sum(int(n) for _, n in dff)
    print(f"[INFO] edge-sensitive flip-flop cells counted in stat: {dff_count}")
    for name, n in dff:
        print(f"    {name}: {n}")

    if "End of script." not in text:
        print("[FAIL] Yosys log does not end with 'End of script.' (run may have aborted)")
        return 1

    ok = not errors and latch_cell_count == 0 and not warnings
    print("RESULT:", "PASS — no unexpected latches" if ok else "FAIL — latches/errors found")
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
