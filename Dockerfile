# Battery test bench ADC sampling controller — FastAPI + Icarus Verilog service.
# The image installs the same Icarus/Yosys package versions that were used to
# produce the measured results in reports/ (Debian bookworm).
FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Icarus Verilog (compile + vvp), Yosys + berkeley-abc (latch synthesis check),
# and curl for the container health check.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        iverilog \
        yosys \
        berkeley-abc \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && iverilog -V | head -1 \
    && yosys -V

WORKDIR /app

# Python dependencies first (better layer caching).
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Project sources (RTL, testbenches, FastAPI app, Yosys script, scripts).
COPY app ./app
COPY rtl ./rtl
COPY sim ./sim
COPY yosys ./yosys
COPY scripts ./scripts
COPY reports ./reports
COPY README.md DELIVERY.md ./

# The Python runner compiles into a per-request temp dir; keep /app/build
# existing as a fallback workspace.
RUN mkdir -p /app/build /app/reports/runs

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=5s --start-period=5s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

# Default: serve the API.  The same image can run verification manually:
#   docker compose run --rm adc-bench-api python3 scripts/verify_scenarios.py
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
