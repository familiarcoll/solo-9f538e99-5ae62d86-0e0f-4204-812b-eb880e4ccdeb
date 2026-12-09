//==============================================================================
// leak_measure_ctrl.v
//
// Leakage-current measurement mode controller for the battery test bench.
// It shares the same single 12-bit ADC (one conversion at a time, result may
// be delayed by an arbitrary number of cycles) and implements a dedicated
// "four raw current codes -> exact average" measurement flow.
//
// Behavior contract
// -----------------
//   - Single clock, synchronous active-high reset, fully synthesizable.
//   - A measurement is started by a one-cycle `start` strobe.  The controller
//     then collects exactly FOUR valid (non-discarded) current (ch1) raw
//     codes and presents their exact average:
//         avg_quotient  = floor(sum / 4)   (= sum >> 2)
//         avg_remainder = sum mod 4
//     so the precise average is quotient + remainder/4.
//   - ADC conversions never overlap: a new adc_start strobe is issued only
//     after the previous conversion's adc_valid has been observed (the ADC
//     itself guarantees one result per start).
//   - First-strobe / channel-switch discard rule in this mode:
//       * the very first conversion of a measurement is discarded;
//       * when the single voltage patrol switches the mux back to current,
//         the first current conversion after the switch is discarded.
//     The voltage patrol itself is a one-off insertion: the voltage channel
//     is selected exactly once for its (single) valid conversion, so there is
//     no second voltage selection whose first sample would need discarding.
//   - A voltage patrol request (`vreq`, one-cycle pulse) may arrive at ANY
//     cycle while a measurement is running.  It is latched at the next safe
//     boundary (a conversion never gets aborted) and serviced exactly once:
//     one valid voltage conversion, after which the current sequence resumes
//     with the switch-discard conversion.  Current samples already
//     accumulated stay valid and still count toward the average.
//   - At most one patrol per measurement; a second pulse while one is already
//     pending/being serviced is ignored.  Pulses while idle are ignored.
//     `vreq_ack` marks the cycle a patrol request was latched.
//   - `busy` is high from start acceptance to the fourth valid current code;
//     `done` pulses for one cycle when the result is complete.
//
// Latch-free style: one sequential always block; every register is assigned
// in the reset branch and receives a default assignment in every clock cycle.
//==============================================================================

module leak_measure_ctrl #(
    parameter integer DATA_W = 12,      // ADC sample width
    parameter integer N_SAMP = 4,       // valid current codes per measurement
    parameter integer SUM_W  = 14       // accumulator width (4*4095 = 16380)
) (
    input  wire               clk,
    input  wire               rst,      // synchronous reset, active high

    // Measurement control.
    input  wire               start,    // one-cycle strobe: begin a measurement
    output reg                busy,     // measurement in progress
    output reg                done,     // one-cycle pulse: result complete

    // Voltage patrol request (one-cycle pulse); latched until serviced.
    input  wire               vreq,
    output reg                vreq_ack, // pulse: the patrol request was latched
    output reg                vreq_pending, // observation: request waiting

    // ADC side: start strobe + mux channel select, delayed result.
    output reg                adc_start,
    output reg                adc_ch,   // 0 = voltage ch0, 1 = current ch1
    input  wire [DATA_W-1:0]  adc_data,
    input  wire               adc_valid,

    // Result: exact average of the four valid current raw codes.
    output reg  [SUM_W-1:0]   sum_reg,  // raw sum of the four valid codes
    output wire [DATA_W-1:0]  avg_quotient,  // floor(sum / 4)
    output wire [1:0]         avg_remainder, // sum mod 4
    output reg  [DATA_W-1:0]  v_data,   // valid voltage conversion raw code
    output reg                v_valid,  // voltage result available

    // Observation/status ports (testbenches and checks).
    output reg  [2:0]         fsm_state,
    output reg  [2:0]         sample_cnt, // valid current codes accumulated
    output reg  [15:0]        discard_count
);

    // FSM states.
    localparam [2:0] S_IDLE   = 3'd0;
    localparam [2:0] S_C_DISC = 3'd1; // current (ch1) discard conversion
    localparam [2:0] S_C_REAL = 3'd2; // current (ch1) valid conversion
    localparam [2:0] S_V_REAL = 3'd3; // voltage (ch0) valid (single) conversion

    // Set when the fourth valid current code has already been accumulated but
    // a patrol still has to be serviced: after the valid voltage conversion
    // the measurement finishes directly (no redundant fifth current run).
    reg finish_after_volt;

    // Sticky per-measurement flag: at most one voltage patrol is serviced.
    reg patrol_seen;

    assign avg_quotient  = sum_reg[SUM_W-1:2];
    assign avg_remainder = sum_reg[1:0];

    always @(posedge clk) begin
        if (rst) begin
            fsm_state         <= S_IDLE;
            busy              <= 1'b0;
            done              <= 1'b0;
            vreq_ack          <= 1'b0;
            vreq_pending      <= 1'b0;
            adc_start         <= 1'b0;
            adc_ch            <= 1'b1; // first strobe selects current
            v_data            <= {DATA_W{1'b0}};
            v_valid           <= 1'b0;
            sum_reg           <= {SUM_W{1'b0}};
            sample_cnt        <= 3'd0;
            discard_count     <= 16'd0;
            finish_after_volt <= 1'b0;
            patrol_seen       <= 1'b0;
        end else begin
            // ---- Defaults (one-cycle pulses / hold unless overridden) ----
            adc_start <= 1'b0;
            done      <= 1'b0;
            vreq_ack  <= 1'b0;

            case (fsm_state)
                //------------------------------------------------------------
                S_IDLE: begin
                    if (start) begin
                        // First strobe after (re)start: always discarded.
                        fsm_state     <= S_C_DISC;
                        busy          <= 1'b1;
                        adc_ch        <= 1'b1;
                        adc_start     <= 1'b1;
                        sample_cnt    <= 3'd0;
                        sum_reg       <= {SUM_W{1'b0}};
                        v_data        <= {DATA_W{1'b0}};
                        v_valid       <= 1'b0;
                        discard_count <= 16'd0;
                        finish_after_volt <= 1'b0;
                        patrol_seen   <= 1'b0;
                        // A patrol pulse on the exact start cycle is accepted.
                        if (vreq) begin
                            vreq_pending <= 1'b1;
                            vreq_ack     <= 1'b1;
                            patrol_seen  <= 1'b1;
                        end
                    end
                    // vreq while idle with no measurement: ignored.
                end

                //------------------------------------------------------------
                // Current discard conversion in flight (first strobe, or the
                // first current conversion after returning from a patrol).
                S_C_DISC: begin
                    if (vreq && !vreq_pending && !patrol_seen) begin
                        vreq_pending <= 1'b1;
                        vreq_ack     <= 1'b1;
                        patrol_seen  <= 1'b1;
                    end
                    if (adc_valid) begin
                        discard_count <= discard_count + 16'd1;
                        // Same channel -> start the real conversion.
                        adc_ch        <= 1'b1;
                        adc_start     <= 1'b1;
                        fsm_state     <= S_C_REAL;
                    end
                end

                //------------------------------------------------------------
                // Current valid conversion in flight.
                S_C_REAL: begin
                    if (vreq && !vreq_pending && !patrol_seen) begin
                        vreq_pending <= 1'b1;
                        vreq_ack     <= 1'b1;
                        patrol_seen  <= 1'b1;
                    end
                    if (adc_valid) begin
                        // Accumulate this valid current raw code.
                        sum_reg    <= sum_reg + {{(SUM_W-DATA_W){1'b0}}, adc_data};
                        sample_cnt <= sample_cnt + 3'd1;
                        if (vreq_pending) begin
                            // A pending patrol has priority over finishing:
                            // even if this was the fourth current code, the
                            // voltage patrol is still serviced first and the
                            // accumulated samples remain valid.  Voltage is
                            // selected only once, so its single conversion is
                            // the valid one (no voltage discard).
                            vreq_pending <= 1'b0;
                            adc_ch       <= 1'b0;
                            adc_start    <= 1'b1;
                            fsm_state    <= S_V_REAL;
                            if (sample_cnt == N_SAMP - 1)
                                finish_after_volt <= 1'b1;
                        end else if (sample_cnt == N_SAMP - 1) begin
                            // Fourth valid current code and no patrol: done.
                            busy      <= 1'b0;
                            done      <= 1'b1;
                            fsm_state <= S_IDLE;
                        end else begin
                            // Same channel -> next real current conversion.
                            adc_ch    <= 1'b1;
                            adc_start <= 1'b1;
                            fsm_state <= S_C_REAL;
                        end
                    end
                end

                //------------------------------------------------------------
                // Voltage valid conversion in flight (the single patrol).
                S_V_REAL: begin
                    // Further pulses are ignored: at most one patrol/measurement.
                    if (adc_valid) begin
                        // Latch the valid voltage raw code.
                        v_data  <= adc_data;
                        v_valid <= 1'b1;
                        if (finish_after_volt) begin
                            // Four current codes were already accumulated:
                            // finish directly, no redundant fifth current run.
                            finish_after_volt <= 1'b0;
                            busy      <= 1'b0;
                            done      <= 1'b1;
                            fsm_state <= S_IDLE;
                        end else begin
                            // Switch back to current: the first conversion
                            // after the channel switch is discarded.
                            adc_ch    <= 1'b1;
                            adc_start <= 1'b1;
                            fsm_state <= S_C_DISC;
                        end
                    end
                end

                default: begin
                    fsm_state <= S_IDLE;
                end
            endcase
        end
    end

endmodule
