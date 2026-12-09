.PHONY: help sim sim-asym sim-leak synth verify verify-leak api docker-up docker-down clean

PYTHON ?= python3
PORT ?= 8000

# User-local bootstrap toolchain in the build sandbox (harmless if absent;
# in Docker and normal installs iverilog/yosys are already on PATH).
# .tools/ivlroot carries the FHS-shaped relocated iverilog/vvp and must win.
export PATH := $(CURDIR)/.tools/ivlroot/usr/bin:$(CURDIR)/.tools/eda/usr/bin:$(PATH)
export LD_LIBRARY_PATH := $(CURDIR)/.tools/eda/usr/lib/x86_64-linux-gnu:$(CURDIR)/.tools/eda/usr/lib:$(LD_LIBRARY_PATH)

help:
	@echo "Targets:"
	@echo "  make sim            Run the canonical sample (default delay=4 stall=2)"
	@echo "  make sim D=20 S=10  Run sample with ADC delay D and reader stall S"
	@echo "  make sim-leak       Run leakage-mode sample (VC=patrol request cycle)"
	@echo "  make synth          Yosys synthesis + unexpected-latch check (both modules)"
	@echo "  make verify         Original two-channel scenarios and write reports/"
	@echo "  make verify-leak    Leakage-mode scenarios (26-cycle budget) + reports/"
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

sim-leak:
	@mkdir -p build/leak
	iverilog -g2012 -Wall -o build/leak/leak.vvp rtl/leak_measure_ctrl.v sim/leak_adc_model.v sim/tb_leak.v
	vvp build/leak/leak.vvp +adc_delay=4 +vreq_cycle=$(or $(VC),12) +i0=100 +i1=200 +i2=300 +i3=400

synth:
	bash scripts/synth_check.sh

verify:
	$(PYTHON) scripts/verify_scenarios.py

verify-leak:
	$(PYTHON) scripts/verify_leak_scenarios.py

api:
	bash scripts/serve_local.sh

docker-up:
	docker compose up --build

docker-down:
	docker compose down

clean:
	rm -rf build
