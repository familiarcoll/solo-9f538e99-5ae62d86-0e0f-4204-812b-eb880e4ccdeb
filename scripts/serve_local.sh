#!/usr/bin/env bash
# Launch the FastAPI service outside Docker, using the user-local bootstrap
# toolchain under .tools/ when present.  On a normal host with iverilog and
# the Python deps installed system-wide, this is equivalent to:
#   python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

PORT="${PORT:-8000}"

# Local Icarus/Yosys prefix (build sandbox only).  The extracted Debian
# iverilog derives its module dir from /proc/self/exe, so the FHS-shaped
# .tools/ivlroot prefix (binaries copied, ivl/ symlinked) must precede the
# raw .tools/eda prefix; harmless when either directory is absent.
if [[ -d "${REPO_ROOT}/.tools/ivlroot/usr/bin" ]]; then
  export PATH="${REPO_ROOT}/.tools/ivlroot/usr/bin:${PATH}"
fi
if [[ -d "${REPO_ROOT}/.tools/eda/usr/bin" ]]; then
  export PATH="${REPO_ROOT}/.tools/eda/usr/bin:${PATH}"
  export LD_LIBRARY_PATH="${REPO_ROOT}/.tools/eda/usr/lib/x86_64-linux-gnu:${REPO_ROOT}/.tools/eda/usr/lib:${LD_LIBRARY_PATH:-}"
fi

# Local pip --target install of FastAPI stack (build sandbox only).
if [[ -d "${REPO_ROOT}/.tools/pylibs" ]]; then
  export PYTHONPATH="${REPO_ROOT}/.tools/pylibs${PYTHONPATH:+:${PYTHONPATH}}"
fi

exec python3 -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT}" "$@"
