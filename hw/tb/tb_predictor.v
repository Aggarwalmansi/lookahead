// Testbench for hw/rtl/predictor.v (PRD 15.2).
//
// Reads TRACE (one 38-bit record per line, 10 hex digits:
// {update, actual[3:0], hist[32:0]}), drives one record per cycle
// back to back, and writes one 16-bit output per record to OUT
// ({pred[3:0], margin[11:0]}, 4 hex digits) and the final weights to
// WEIGHTS_OUT (same layout as the INIT file). Plusargs:
//   +trace=<path> +n=<records> +out=<path> +weights_out=<path>
// The weight file to start from is the predictor's INIT_FILE parameter.

`timescale 1ns/1ps
`default_nettype none

module tb_predictor;
    parameter INIT_FILE = "";
    localparam integer MAXN = 262144;

    reg clk = 1'b0;
    reg rst = 1'b1;
    reg valid_in = 1'b0;
    reg [32:0] hist_in = 33'd0;
    reg [3:0] actual_in = 4'd0;
    reg update_in = 1'b0;
    wire [3:0] pred_out;
    wire [11:0] margin_out;
    wire valid_out;

    predictor #(.INIT_FILE(INIT_FILE)) dut (
        .clk(clk), .rst(rst), .valid_in(valid_in), .hist_in(hist_in),
        .actual_in(actual_in), .update_in(update_in),
        .pred_out(pred_out), .margin_out(margin_out), .valid_out(valid_out)
    );

    always #5 clk = ~clk;

    reg [37:0] trace [0:MAXN-1];
    reg [8*512-1:0] trace_path, out_path, wout_path;
    integer n, i, got, fd, fw, k, cycles, first_valid;

    initial begin
        if (!$value$plusargs("trace=%s", trace_path)) trace_path = "trace.hex";
        if (!$value$plusargs("out=%s", out_path)) out_path = "out.hex";
        if (!$value$plusargs("weights_out=%s", wout_path)) wout_path = "weights_out.hex";
        if (!$value$plusargs("n=%d", n)) n = 0;
        if (n <= 0 || n > MAXN) begin
            $display("tb: +n=<records> required, 1..%0d", MAXN);
            $finish;
        end
        $readmemh(trace_path, trace, 0, n - 1);
        if ($test$plusargs("vcd")) begin
            $dumpfile("build/wave.vcd");
            $dumpvars(0, tb_predictor);
        end
        fd = $fopen(out_path, "w");
        got = 0;
        cycles = 0;
        first_valid = -1;

        repeat (3) @(posedge clk);
        @(negedge clk) rst = 1'b0;
        for (i = 0; i < n; i = i + 1) begin
            @(negedge clk);
            valid_in  = 1'b1;
            hist_in   = trace[i][32:0];
            actual_in = trace[i][36:33];
            update_in = trace[i][37];
        end
        @(negedge clk) valid_in = 1'b0;
        // drain the pipeline
        while (got < n) @(posedge clk);
        repeat (2) @(posedge clk);
        $fclose(fd);
        fw = $fopen(wout_path, "w");
        for (k = 0; k < 16 * 34; k = k + 1) $fwrite(fw, "%02x\n", dut.W[k*8 +: 8]);
        $fclose(fw);
        $display("tb: %0d records, %0d outputs, first output %0d cycles after the first input",
                 n, got, first_valid);
        $finish;
    end

    // count cycles from the first valid input to the first valid output
    always @(posedge clk) begin
        if (valid_in || cycles > 0) cycles = cycles + 1;
        if (valid_out) begin
            if (first_valid < 0) first_valid = cycles - 1;
            $fwrite(fd, "%04x\n", {pred_out, margin_out});
            got = got + 1;
        end
    end
endmodule

`default_nettype wire
