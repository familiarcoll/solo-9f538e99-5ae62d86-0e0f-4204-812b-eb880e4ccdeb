//==============================================================================
// leak_adc_model.v -- behavioral ADC model for the leakage measurement bench.
// (Simulation only.)
//
// Same timing contract as sim/adc_model.v:
//   - one conversion at a time (the controller never overlaps starts);
//   - when adc_start is sampled high, adc_valid pulses DELAY cycles later
//     (+adc_delay=<n> plusarg, default 4; delay 0 -> valid on the next edge).
//
// Data contract (12-bit raw codes):
//   - the model mirrors the controller's discard rule locally.  The very
//     first conversion of a measurement is a discard, and so is the first
//     CURRENT conversion after returning from a voltage patrol (a channel
//     switch back to current).  The voltage channel is selected exactly once
//     per patrol and that single conversion is valid, so it is never
//     discarded (tracked on `discard_q`, also emitted on the trace);
//   - current ch1 VALID conversions return the four API-supplied raw codes
//     (+i0..+i3 plusargs) in order; discard conversions return a filler
//     pattern and never consume an API code;
//   - voltage ch0 VALID conversions return a deterministic
//     0x500 + 13*(v_index-1) pattern indexed by real voltage conversions.
//==============================================================================

module leak_adc_model #(
    parameter integer DATA_W = 12,
    parameter integer DELAY  = 4
) (
    input  wire               clk,
    input  wire               rst,
    input  wire               adc_start,
    input  wire               adc_ch,
    output reg  [DATA_W-1:0]  adc_data,
    output reg                adc_valid,
    output reg                discard_q    // 1 while the in-flight/done conv is a discard
);

    reg [31:0] wait_left;
    reg [31:0] conv_seq;      // total conversions started
    reg [31:0] delay_cycles;  // runtime override via +adc_delay=
    reg        busy;
    reg        ch_q;

    // Running indices of real conversions per channel.
    reg [7:0]  cur_real_idx;  // real current conversions returned
    reg [7:0]  vol_real_idx;  // real voltage conversions returned

    // Local mirror of the controller's discard decision.
    reg        ever_started;
    reg        start_disc;    // discard flag captured at the start edge
    reg        ch_was_voltage; // previous strobe selected voltage ch0

    // Four current raw codes from plusargs.
    reg [DATA_W-1:0] i_code [0:3];

    integer k;
    integer tmp_i;

    initial begin
        delay_cycles = DELAY;
        if ($value$plusargs("adc_delay=%d", tmp_i)) delay_cycles = tmp_i;
        for (k = 0; k < 4; k = k + 1) i_code[k] = 12'd0;
        if ($value$plusargs("i0=%d", tmp_i)) i_code[0] = tmp_i[DATA_W-1:0];
        if ($value$plusargs("i1=%d", tmp_i)) i_code[1] = tmp_i[DATA_W-1:0];
        if ($value$plusargs("i2=%d", tmp_i)) i_code[2] = tmp_i[DATA_W-1:0];
        if ($value$plusargs("i3=%d", tmp_i)) i_code[3] = tmp_i[DATA_W-1:0];
    end

    always @(posedge clk) begin
        if (rst) begin
            adc_valid    <= 1'b0;
            adc_data     <= {DATA_W{1'b0}};
            discard_q    <= 1'b0;
            wait_left    <= 32'd0;
            conv_seq     <= 32'd0;
            busy         <= 1'b0;
            ch_q         <= 1'b0;
            cur_real_idx <= 8'd0;
            vol_real_idx <= 8'd0;
            ever_started <= 1'b0;
            start_disc   <= 1'b0;
            ch_was_voltage <= 1'b0;
        end else begin
            adc_valid <= 1'b0; // one-cycle pulse

            if (adc_start) begin
                busy       <= 1'b1;
                ch_q       <= adc_ch;
                conv_seq   <= conv_seq + 32'd1;
                wait_left  <= (delay_cycles < 1) ? 32'd0 : delay_cycles - 32'd1;
                // Mirror the controller's discard rule:
                //  - first conversion of a measurement (on current);
                //  - first CURRENT conversion after a voltage patrol, i.e.
                //    a current strobe while the previous strobe was voltage;
                //  - the single voltage strobe per patrol is always valid.
                if (!ever_started)
                    start_disc <= 1'b1;
                else if (adc_ch == 1'b1 && ch_was_voltage)
                    start_disc <= 1'b1;
                else
                    start_disc <= 1'b0;
                discard_q  <= (!ever_started) ||
                              (adc_ch == 1'b1 && ch_was_voltage);
                ever_started  <= 1'b1;
                ch_was_voltage <= (adc_ch == 1'b0);
            end else if (busy) begin
                if (wait_left == 32'd0) begin
                    busy      <= 1'b0;
                    adc_valid <= 1'b1;
                    discard_q <= start_disc;
                    if (start_disc) begin
                        // Filler data; the controller discards this result.
                        adc_data <= (12'hBAD ^ conv_seq[11:0]) & 12'hFFF;
                    end else if (ch_q == 1'b0) begin
                        // Voltage channel deterministic pattern.
                        vol_real_idx <= vol_real_idx + 8'd1;
                        adc_data <= (12'h500 + 12'd13 * (vol_real_idx + 8'd1))
                                    & 12'hFFF;
                    end else begin
                        // Current channel: API-supplied raw codes in order.
                        adc_data      <= i_code[cur_real_idx[1:0]];
                        cur_real_idx  <= cur_real_idx + 8'd1;
                    end
                end else begin
                    wait_left <= wait_left - 32'd1;
                end
            end
        end
    end

endmodule
