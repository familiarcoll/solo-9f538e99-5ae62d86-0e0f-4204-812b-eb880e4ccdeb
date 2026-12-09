#!/usr/bin/env bash
# Run the in-repository two-channel sample directly with Icarus Verilog.
#
# Usage:
#   sim/run_sample.sh [adc_delay] [reader_stall]
# Examples:
#   sim/run_sample.sh                 # defaults: delay=4 stall=2
#   sim/run_sample.sh 20 10
#
# Tools are resolved from PATH ($IVERILOG / $VVP overrides respected) and, as a
# fallback, from the user-local bootstrap prefix .tools/eda used in the build
# sandbox.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

ADC_DELAY="${1:-4}"
READER_STALL="${2:-2}"

if [[ -z "${IVERILOG:-}" ]] && command -v iverilog >/dev/null 2>&1; then
  IVERILOG="$(command -v iverilog)"
fi
if [[ -z "${VVP:-}" ]] && command -v vvp >/dev/null 2>&1; then
  VVP="$(command -v vvp)"
fi
# The FHS-shaped relocated prefix resolves iverilog's hardcoded module path.
IVLROOT_BIN="${REPO_ROOT}/.tools/ivlroot/usr/bin"
LOCAL_BIN="${REPO_ROOT}/.tools/eda/usr/bin"
[[ -x "${IVLROOT_BIN}/iverilog" ]] && IVERILOG="${IVERILOG:-${IVLROOT_BIN}/iverilog}"
[[ -x "${IVLROOT_BIN}/vvp" ]]       && VVP="${VVP:-${IVLROOT_BIN}/vvp}"
[[ -x "${LOCAL_BIN}/iverilog" ]] && IVERILOG="${IVERILOG:-${LOCAL_BIN}/iverilog}"
[[ -x "${LOCAL_BIN}/vvp" ]]       && VVP="${VVP:-${LOCAL_BIN}/vvp}"
export PATH="${IVLROOT_BIN}:${LOCAL_BIN}:${PATH}"
export LD_LIBRARY_PATH="${REPO_ROOT}/.tools/eda/usr/lib/x86_64-linux-gnu:${REPO_ROOT}/.tools/eda/usr/lib:${LD_LIBRARY_PATH:-}"

WORKDIR="$(mktemp -d)"
trap 'rm -rf "${WORKDIR}"' EXIT
VVP_FILE="${WORKDIR}/sample.vvp"

echo "== iverilog compile =="
"${IVERILOG:-iverilog}" -g2012 -Wall -o "${VVP_FILE}" \
  "${REPO_ROOT}/rtl/adc_sample_ctrl.v" \
  "${REPO_ROOT}/sim/adc_model.v" \
  "${REPO_ROOT}/sim/tb_sample.v"

echo "== vvp run: +adc_delay=${ADC_DELAY} +reader_stall=${READER_STALL} =="
"${VVP:-vvp}" "${VVP_FILE}" \
  "+adc_delay=${ADC_DELAY}" "+reader_stall=${READER_STALL}"
