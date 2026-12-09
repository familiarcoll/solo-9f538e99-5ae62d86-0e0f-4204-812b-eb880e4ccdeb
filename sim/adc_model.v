//==============================================================================
// adc_model.v -- behavioral model of the shared 12-bit ADC (simulation only).
//
// One conversion at a time.  When adc_start is sampled high at a clock edge
// the model latches the channel select and raises adc_valid after DELAY
// clock cycles (parameter, overridable via plusarg in the testbench).
//
// The returned sample is deterministic and tagged by channel/conversion index
// so a scoreboard can check that delivered readings match the conversion
// result that was produced.
//==============================================================================

module adc_model #(
    parameter integer DATA_W = 12,
    parameter integer DELAY  = 4
) (
    input  wire              clk,
    input  wire              rst,
    input  wire              adc_start,
    input  wire              adc_ch,
    output reg  [DATA_W-1:0] adc_data,
    output reg               adc_valid
);

    reg [31:0] wait_left;
    reg [31:0] conv_seq;     // total conversions started
    reg [31:0] delay_cycles; // runtime override via +adc_delay=
    reg        busy;
    reg        ch_q;

    // Runtime delay override (same plusarg the testbench reads).
    initial begin
        integer d;
        delay_cycles = DELAY;
        if ($value$plusargs("adc_delay=%d", d)) delay_cycles = d;
    end

    always @(posedge clk) begin
        if (rst) begin
            adc_valid <= 1'b0;
            adc_data  <= {DATA_W{1'b0}};
            wait_left <= 32'd0;
            conv_seq  <= 32'd0;
            busy      <= 1'b0;
            ch_q      <= 1'b0;
        end else begin
            adc_valid <= 1'b0; // valid is a one-cycle pulse

            if (adc_start) begin
                // Start a conversion (the controller guarantees no overlap).
                busy      <= 1'b1;
                ch_q      <= adc_ch;
                conv_seq  <= conv_seq + 32'd1;
                wait_left <= (delay_cycles < 1) ? 32'd0 : delay_cycles - 32'd1;
            end else if (busy) begin
                if (wait_left == 32'd0) begin
                    // Conversion result ready this edge.
                    busy      <= 1'b0;
                    adc_valid <= 1'b1;
                    // Deterministic 12-bit patterns:
                    //  ch0 (voltage): base 1200 + 17*(seq-1)
                    //  ch1 (current): base 2400 + 29*(seq-1)
                    if (ch_q == 1'b0)
                        adc_data <= (12'd1200 + 12'd17 * conv_seq) & 12'hFFF;
                    else
                        adc_data <= (12'd2400 + 12'd29 * conv_seq) & 12'hFFF;
                end else begin
                    wait_left <= wait_left - 32'd1;
                end
            end
        end
    end

endmodule
