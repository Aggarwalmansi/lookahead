# M4-HW Verilog predictor (PRD 15.2). Run from the repo root as `make -C hw <target>`.
#   sim    Icarus Verilog simulation of tb/tb_predictor.v on data/trace.hex
#   check  golden model vs RTL, bit for bit (outputs and final weights)
#   synth  Yosys synthesis + stat -> reports/
#   wave   VCD of the first WAVE_N records (GTKWave: gtkwave build/wave.vcd)
#   trace  rebuild data/ from the datasets (needs data/ltf, data/splits)

PYTHON   ?= uv run python
IVERILOG ?= iverilog
VVP      ?= vvp
YOSYS    ?= yosys
BUILD    := build
TRACE    := data/trace.hex
INIT     := data/weights_init.hex
N         = $(shell wc -l < $(TRACE) | tr -d ' ')
WAVE_N   ?= 64

.PHONY: sim check synth wave trace clean

$(BUILD)/tb.vvp: rtl/predictor.v tb/tb_predictor.v
	@mkdir -p $(BUILD)
	$(IVERILOG) -g2012 -Wall -o $@ -P tb_predictor.INIT_FILE=\"$(INIT)\" rtl/predictor.v tb/tb_predictor.v

sim: $(BUILD)/tb.vvp
	$(VVP) -n $< +trace=$(TRACE) +n=$(N) +out=$(BUILD)/out.hex +weights_out=$(BUILD)/weights_out.hex | tee $(BUILD)/sim.log

$(BUILD)/golden.hex: $(TRACE) $(INIT) golden.py ../src/lookahead/predict/hw_perceptron.py
	$(PYTHON) golden.py expect

check: sim $(BUILD)/golden.hex
	$(PYTHON) golden.py check

synth: rtl/predictor.v
	@mkdir -p reports
	$(YOSYS) -q -p "read_verilog rtl/predictor.v; synth -top predictor; tee -o reports/stat.txt stat; tee -q -o reports/stat.json stat -json"

wave: $(BUILD)/tb.vvp
	$(VVP) -n $< +trace=$(TRACE) +n=$(WAVE_N) +out=$(BUILD)/wave_out.hex +weights_out=$(BUILD)/wave_weights.hex +vcd

trace:
	$(PYTHON) golden.py trace

clean:
	rm -rf $(BUILD)
