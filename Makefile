.PHONY: help sim sim-asym synth verify api docker-up docker-down clean

PYTHON ?= python3
PORT ?= 8000

# User-local bootstrap toolchain in the build sandbox (harmless if absent;
# in Docker and normal installs iverilog/yosys are already on PATH).
export PATH := $(CURDIR)/.tools/eda/usr/bin:$(PATH)
export LD_LIBRARY_PATH := $(CURDIR)/.tools/eda/usr/lib/x86_64-linux-gnu:$(CURDIR)/.tools/eda/usr/lib:$(LD_LIBRARY_PATH)

help:
	@echo "Targets:"
	@echo "  make sim            Run the canonical sample (default delay=4 stall=2)"
	@echo "  make sim D=20 S=10  Run sample with ADC delay D and reader stall S"
	@echo "  make synth          Yosys synthesis + unexpected-latch check"
	@echo "  make verify         Run all key scenarios and write reports/"
	@echo "  make api            Run FastAPI locally on http://localhost:$(PORT)/docs"
	@echo "  make docker-up      Build and start via Docker Compose"
	@echo "  make docker-down    Stop Docker Compose stack"
	@echo "  make clean          Remove build artifacts"

sim:
	bash sim/run_sample.sh $(D) $(S)

sim-asym:
	@mkdir -p build/asym
	iverilog -g2012 -Wall -o build/asym/asym.vvp rtl/adc_sample_ctrl.v sim/adc_model.v sim/tb_asym.v
	vvp build/asym/asym.vvp +adc_delay=4 +reader_stall=2

synth:
	bash scripts/synth_check.sh

verify:
	$(PYTHON) scripts/verify_scenarios.py

api:
	bash scripts/serve_local.sh

docker-up:
	docker compose up --build

docker-down:
	docker compose down

clean:
	rm -rf build
