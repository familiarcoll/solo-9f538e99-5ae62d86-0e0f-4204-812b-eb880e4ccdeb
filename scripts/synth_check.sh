#!/usr/bin/env bash
# Run Yosys synthesis on both RTL modules and fail if unexpected latches are
# inferred.  Writes:
#   reports/yosys_synth.log       + reports/adc_sample_ctrl_synth.v
#   reports/leak_yosys_synth.log  + reports/leak_measure_ctrl_synth.v
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

# Resolve Yosys: PATH first, then the user-local bootstrap prefix used in the
# build sandbox (.tools/eda).  The Docker image installs yosys via apt.
if command -v yosys >/dev/null 2>&1; then
  YOSYS="$(command -v yosys)"
elif [[ -x "${REPO_ROOT}/.tools/eda/usr/bin/yosys" ]]; then
  YOSYS="${REPO_ROOT}/.tools/eda/usr/bin/yosys"
  export PATH="${REPO_ROOT}/.tools/eda/usr/bin:${PATH}"
  export LD_LIBRARY_PATH="${REPO_ROOT}/.tools/eda/usr/lib/x86_64-linux-gnu:${REPO_ROOT}/.tools/eda/usr/lib:${LD_LIBRARY_PATH:-}"
else
  echo "ERROR: yosys not found. Install with 'apt-get install yosys berkeley-abc'." >&2
  exit 127
fi

mkdir -p reports
echo "== Using Yosys: ${YOSYS} =="
"${YOSYS}" -V

# Full synth (includes ABC mapping); berkeley-abc must be on PATH.
echo "== [1/2] adc_sample_ctrl =="
"${YOSYS}" -s yosys/synth_check.ys 2>&1 | tee reports/yosys_synth.log
python3 "${SCRIPT_DIR}/check_latches.py" reports/yosys_synth.log

echo "== [2/2] leak_measure_ctrl =="
"${YOSYS}" -s yosys/leak_synth_check.ys 2>&1 | tee reports/leak_yosys_synth.log
python3 "${SCRIPT_DIR}/check_latches.py" reports/leak_yosys_synth.log

echo "== Both modules synthesized latch-free =="
