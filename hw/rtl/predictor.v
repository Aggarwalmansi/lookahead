// Lookahead M4-HW: perceptron tool-group predictor (PRD 15.1; ADR 0011).
//
// Bit-exact with src/lookahead/predict/hw_perceptron.py (the golden model).
//
//   16 classes (4-bit tool groups); 33 history bits:
//     hist_in[4j+3:4j] = group of the (j+1)-th most recent call, j = 0..7
//     hist_in[32]      = the most recent call failed
//   x_i = +1 if hist_in[i] else -1
//   score[c] = bias[c] + sum_i w[c][i] * x_i      (8-bit saturating weights)
//   pred = argmax score (lowest index on ties); margin = top - second, sat. 12 bits
//   training (update_in): rival = best class != actual; if pred != actual or
//     score[actual] - score[rival] <= THETA: w[actual] += x, w[rival] -= x,
//     bias[actual] += 1, bias[rival] -= 1 (saturating).  THETA = 77.
//
// Pipeline, one record per cycle, latency 3 cycles:
//   S1 register inputs; S2 dot products (adder tree) -> registered scores;
//   S3 argmax, margin, training decision -> registered outputs + weight write.
// With back-to-back records the scores of record k see the updates of records
// <= k-2 (delayed update, as in hardware branch predictors).
//
// The weights are state: rst clears the pipeline only. INIT_FILE ($readmemh,
// one byte per line: class 0 bias, w[0..32], class 1 bias, ...) loads trained
// weights in simulation; synthesis leaves them to the FPGA bitstream / reset-free init.

`timescale 1ns/1ps
`default_nettype none

module predictor #(
    parameter INIT_FILE = ""
) (
    input  wire        clk,
    input  wire        rst,
    input  wire        valid_in,
    input  wire [32:0] hist_in,
    input  wire [3:0]  actual_in,
    input  wire        update_in,
    output reg  [3:0]  pred_out,
    output reg  [11:0] margin_out,
    output reg         valid_out
);
    localparam integer NC = 16;       // classes
    localparam integer NB = 33;       // history bits
    localparam integer NW = NB + 1;   // weights per class (bias first)
    localparam integer THETA = 77;    // floor(1.93 * 33 + 14)

    // Weights, flat: byte k = c*NW + j; j = 0 is the bias, j = i+1 is w[c][i].
    reg [NC*NW*8-1:0] W;

`ifndef SYNTHESIS
    reg [7:0] init_mem [0:NC*NW-1];
    integer k0;
    initial begin
        W = {NC*NW*8{1'b0}};
        if (INIT_FILE != "") begin
            $readmemh(INIT_FILE, init_mem);
            for (k0 = 0; k0 < NC*NW; k0 = k0 + 1) W[k0*8 +: 8] = init_mem[k0];
        end
    end
`endif

    function signed [7:0] sat;
        input signed [8:0] v;
        begin
            if (v > 9'sd127) sat = 8'sd127;
            else if (v < -9'sd128) sat = -8'sd128;
            else sat = v[7:0];
        end
    endfunction

    // ---------------------------------------------------------------- S1
    reg        s1_v, s1_u;
    reg [32:0] s1_x;
    reg [3:0]  s1_a;
    always @(posedge clk) begin
        if (rst) s1_v <= 1'b0;
        else     s1_v <= valid_in;
        s1_x <= hist_in;
        s1_a <= actual_in;
        s1_u <= update_in;
    end

    // ---------------------------------------------------------------- S2
    reg signed [15:0] score [0:NC-1];
    integer c2, i2;
    reg signed [15:0] acc;
    always @* begin
        for (c2 = 0; c2 < NC; c2 = c2 + 1) begin
            acc = {{8{W[(c2*NW)*8 + 7]}}, W[(c2*NW)*8 +: 8]};
            for (i2 = 0; i2 < NB; i2 = i2 + 1) begin
                if (s1_x[i2]) acc = acc + {{8{W[(c2*NW+i2+1)*8 + 7]}}, W[(c2*NW+i2+1)*8 +: 8]};
                else          acc = acc - {{8{W[(c2*NW+i2+1)*8 + 7]}}, W[(c2*NW+i2+1)*8 +: 8]};
            end
            score[c2] = acc;
        end
    end

    reg               s2_v, s2_u;
    reg [32:0]        s2_x;
    reg [3:0]         s2_a;
    reg [NC*16-1:0]   s2_s;  // registered scores, 16 bits each
    integer c2r;
    always @(posedge clk) begin
        if (rst) s2_v <= 1'b0;
        else     s2_v <= s1_v;
        s2_x <= s1_x;
        s2_a <= s1_a;
        s2_u <= s1_u;
        for (c2r = 0; c2r < NC; c2r = c2r + 1) s2_s[c2r*16 +: 16] <= score[c2r];
    end

    // ---------------------------------------------------------------- S3
    reg [3:0] pred, rival;
    reg signed [15:0] top, second, rv, sa, sc;
    reg signed [16:0] diff, dsa;
    reg [11:0] margin;
    reg train;
    integer c3;
    always @* begin
        pred = 4'd0;
        top  = s2_s[15:0];
        for (c3 = 1; c3 < NC; c3 = c3 + 1) begin
            sc = s2_s[c3*16 +: 16];
            if (sc > top) begin top = sc; pred = c3[3:0]; end
        end
        second = 16'sh8000;  // most negative
        rival  = 4'd0;
        rv     = 16'sh8000;
        for (c3 = 0; c3 < NC; c3 = c3 + 1) begin
            sc = s2_s[c3*16 +: 16];
            if (c3[3:0] != pred && sc > second) second = sc;
        end
        // rival: best class other than actual, lowest index on ties
        begin : find_rival
            reg found;
            found = 1'b0;
            for (c3 = 0; c3 < NC; c3 = c3 + 1) begin
                sc = s2_s[c3*16 +: 16];
                if (c3[3:0] != s2_a && (!found || sc > rv)) begin
                    rv = sc; rival = c3[3:0]; found = 1'b1;
                end
            end
        end
        diff = top - second;  // >= 0
        margin = (diff > 17'sd4095) ? 12'd4095 : diff[11:0];
        sa = s2_s[s2_a*16 +: 16];
        dsa = sa - rv;
        train = s2_u && ((pred != s2_a) || (dsa <= THETA));
    end

    integer c4, j4;
    always @(posedge clk) begin
        if (rst) valid_out <= 1'b0;
        else     valid_out <= s2_v;
        pred_out   <= pred;
        margin_out <= margin;
        if (!rst && s2_v && train) begin
            for (c4 = 0; c4 < NC; c4 = c4 + 1) begin
                if (c4[3:0] == s2_a || c4[3:0] == rival) begin
                    // bias: +1 for actual, -1 for rival
                    W[(c4*NW)*8 +: 8] <= sat({W[(c4*NW)*8 + 7], W[(c4*NW)*8 +: 8]}
                                             + ((c4[3:0] == s2_a) ? 9'sd1 : -9'sd1));
                    for (j4 = 0; j4 < NB; j4 = j4 + 1) begin
                        // +x for actual, -x for rival; x = +1 if the bit is set
                        W[(c4*NW+j4+1)*8 +: 8] <= sat({W[(c4*NW+j4+1)*8 + 7], W[(c4*NW+j4+1)*8 +: 8]}
                            + (((c4[3:0] == s2_a) == s2_x[j4]) ? 9'sd1 : -9'sd1));
                    end
                end
            end
        end
    end
endmodule

`default_nettype wire
