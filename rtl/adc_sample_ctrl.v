//==============================================================================
// adc_sample_ctrl.v
//
// Two-channel sampling controller for a battery test bench that shares one
// 12-bit ADC between a voltage channel (ch0) and a current channel (ch1).
//
//   - Single clock, synchronous active-high reset.
//   - Each channel requests samples through an independent ready/valid
//     request stream (req_valid[c] / req_ready[c]).
//   - The ADC performs one conversion at a time and its result may be
//     delayed arbitrarily (adc_start -> adc_valid latency).
//   - The first conversion after reset's first strobe is discarded, and so
//     is the first conversion after every channel selection switch.
//   - Every accepted request produces exactly one delivered reading.
//   - A completed reading is presented on a shared ready/valid output port;
//     rd_data / rd_ch / rd_valid stay stable until the rd_ready handshake.
//   - Scheduler is strict round-robin between the two channels at delivery
//     granularity.  While one channel waits for its next sample the other
//     channel can deliver at most one sample (inside the required bound 2).
//
// Fully synchronous single always-block implementation: every state register
// is assigned under reset and in every FSM branch, so synthesis infers no
// latches.
//==============================================================================

module adc_sample_ctrl #(
    parameter integer DATA_W = 12,   // ADC sample width
    parameter integer Q_DEPTH = 4     // per-channel accepted-request queue depth
) (
    input  wire              clk,
    input  wire              rst,        // synchronous reset, active high

    // Per-channel request interface (valid/ready), bit [0] = voltage ch0,
    // bit [1] = current ch1.  A request is accepted on the cycle
    // req_valid[c] && req_ready[c].
    input  wire [1:0]        req_valid,
    output wire [1:0]        req_ready,

    // Shared read/delivery interface (valid/ready).  Payload and channel id
    // are held stable until the handshake.
    output reg  [DATA_W-1:0] rd_data,
    output reg               rd_ch,      // 0 = ch0, 1 = ch1
    output reg               rd_valid,
    input  wire              rd_ready,

    // ADC side: start strobe + mux channel select, delayed result.
    output reg               adc_start,
    output reg               adc_ch,     // 0 = ch0, 1 = ch1
    input  wire [DATA_W-1:0] adc_data,
    input  wire              adc_valid,

    // Observation/status ports (used by testbenches and checks).
    output reg  [15:0]       discard_count,  // discarded conversion results
    output reg  [15:0]       deliver_count,  // completed read handshakes
    output reg  [2:0]        fsm_state       // 0 IDLE,1 WAIT_DISC,2 WAIT_CONV,3 OUT
);

    // FSM states.
    localparam [2:0] S_IDLE      = 3'd0;
    localparam [2:0] S_WAIT_DISC = 3'd1; // discard conversion in progress
    localparam [2:0] S_WAIT_CONV = 3'd2; // real conversion in progress
    localparam [2:0] S_OUT       = 3'd3; // holding a reading for the reader

    localparam integer QD = Q_DEPTH;

    // Per-channel counters:
    //   acc[c] = requests accepted on the request interface
    //   srv[c] = requests selected by the scheduler (a conversion sequence)
    //   pending = acc - srv  (accepted but not yet scheduled)
    // Separate counters avoid multiple NBA updates to one register in a cycle.
    reg [7:0] acc0, acc1;
    reg [7:0] srv0, srv1;

    // Round-robin preference pointer: channel tried first from S_IDLE.
    reg       rr_ptr;

    // In-flight sequence state.
    reg       cur_ch;         // channel being converted/delivered
    reg       last_start_ch;  // channel of the most recent ADC strobe
    reg       ever_started;   // at least one strobe since reset
    reg       conv_is_disc;   // current/next conversion is a discard

    //--------------------------------------------------------------------------
    // Request ready: each channel has a small counting queue with room.
    //--------------------------------------------------------------------------
    wire [7:0] pend0 = acc0 - srv0;
    wire [7:0] pend1 = acc1 - srv1;
    assign req_ready[0] = (pend0 < QD);
    assign req_ready[1] = (pend1 < QD);

    //--------------------------------------------------------------------------
    // Round-robin pick: start at rr_ptr, otherwise take the other channel.
    //--------------------------------------------------------------------------
    reg       pick_ch;
    reg       pick_valid;
    always @(*) begin
        pick_valid = 1'b0;
        pick_ch    = rr_ptr;
        if (rr_ptr == 1'b0) begin
            if (pend0 > 8'd0) begin
                pick_ch    = 1'b0;
                pick_valid = 1'b1;
            end else if (pend1 > 8'd0) begin
                pick_ch    = 1'b1;
                pick_valid = 1'b1;
            end
        end else begin
            if (pend1 > 8'd0) begin
                pick_ch    = 1'b1;
                pick_valid = 1'b1;
            end else if (pend0 > 8'd0) begin
                pick_ch    = 1'b0;
                pick_valid = 1'b1;
            end
        end
    end

    //--------------------------------------------------------------------------
    // Main sequential logic: counters + FSM + output registers.
    //--------------------------------------------------------------------------
    always @(posedge clk) begin
        if (rst) begin
            fsm_state     <= S_IDLE;
            rd_data       <= {DATA_W{1'b0}};
            rd_ch         <= 1'b0;
            rd_valid      <= 1'b0;
            adc_start     <= 1'b0;
            adc_ch        <= 1'b0;
            discard_count <= 16'd0;
            deliver_count <= 16'd0;
            rr_ptr        <= 1'b0;
            cur_ch        <= 1'b0;
            last_start_ch <= 1'b0;
            ever_started  <= 1'b0;
            conv_is_disc  <= 1'b0;
            acc0          <= 8'd0;
            acc1          <= 8'd0;
            srv0          <= 8'd0;
            srv1          <= 8'd0;
        end else begin
            // ---- Request acceptance accounting -----------------------------
            if (req_valid[0] && req_ready[0]) acc0 <= acc0 + 8'd1;
            if (req_valid[1] && req_ready[1]) acc1 <= acc1 + 8'd1;

            // ---- Default: adc_start is a one-cycle strobe -----------------
            adc_start <= 1'b0;

            // ---- FSM ------------------------------------------------------
            case (fsm_state)
                S_IDLE: begin
                    if (pick_valid) begin
                        cur_ch        <= pick_ch;
                        adc_ch        <= pick_ch;
                        // Discard rule evaluated on CURRENT state:
                        // first strobe after reset, or channel switch.
                        conv_is_disc  <= (!ever_started) ||
                                         (pick_ch != last_start_ch);
                        ever_started  <= 1'b1;
                        last_start_ch <= pick_ch;

                        // Consume one queued request for the picked channel.
                        if (pick_ch == 1'b0) srv0 <= srv0 + 8'd1;
                        else                 srv1 <= srv1 + 8'd1;

                        adc_start <= 1'b1; // sampled by the ADC next edge

                        if ((!ever_started) || (pick_ch != last_start_ch))
                            fsm_state <= S_WAIT_DISC;
                        else
                            fsm_state <= S_WAIT_CONV;
                    end
                end

                S_WAIT_DISC: begin
                    if (adc_valid) begin
                        // Throw away this conversion result, count it, then
                        // start the real conversion for the same channel.
                        discard_count <= discard_count + 16'd1;
                        conv_is_disc  <= 1'b0;
                        adc_ch        <= cur_ch;
                        adc_start     <= 1'b1;
                        fsm_state     <= S_WAIT_CONV;
                    end
                end

                S_WAIT_CONV: begin
                    if (adc_valid) begin
                        // Real reading ready: park it on the output port and
                        // hold valid/data/channel until the reader handshake.
                        rd_data   <= adc_data;
                        rd_ch     <= cur_ch;
                        rd_valid  <= 1'b1;
                        fsm_state <= S_OUT;
                    end
                end

                S_OUT: begin
                    if (rd_ready) begin
                        // Handshake completed: deassert valid and schedule next.
                        rd_valid      <= 1'b0;
                        deliver_count <= deliver_count + 16'd1;
                        // Prefer the other channel next (strict alternation
                        // while both channels have work).
                        rr_ptr        <= cur_ch ^ 1'b1;
                        fsm_state     <= S_IDLE;
                    end
                end

                default: begin
                    fsm_state <= S_IDLE;
                end
            endcase
        end
    end

endmodule
