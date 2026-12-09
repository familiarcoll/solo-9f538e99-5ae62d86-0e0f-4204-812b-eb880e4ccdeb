//==============================================================================
// tb_asym.v -- key corner scenario: skewed two-channel traffic.
//
//   - ch0 (voltage) requests 4 samples back-to-back right after reset.
//   - ch1 (current) waits until ch0's FIRST delivery handshake, then requests
//     2 samples back-to-back.
//
// This exercises:
//   * consecutive same-channel service without a redundant discard,
//   * discard on every channel switch and on the first strobe after reset,
//   * the fairness bound under skew (the second ch1 request's interval can
//     contain exactly two ch0 deliveries).
//
// Same @@CYC / @@ACK / @@CSTART / @@CDONE / @@DELIVER / @@CHECK / @@END
// line protocol as tb_sample.v, so scripts/verify_scenarios.py can parse it
// with app.traceparse.parse_trace.  Default timing +adc_delay=4
// +reader_stall=2; other timing is accepted but the count expectations below
// are traffic/order invariants (cycle numbers move, counts do not).
//==============================================================================

`timescale 1ns/1ps

module tb_asym;

    localparam integer DATA_W = 12;
    localparam integer CH0_N   = 4;
    localparam integer CH1_N   = 2;
    localparam integer TOTAL   = CH0_N + CH1_N; // 6 deliveries

    reg clk;
    reg rst;
    initial clk = 1'b0;
    always #5 clk = ~clk;

    integer ADC_DELAY;
    integer READER_STALL;

    reg [1:0] req_valid;
    wire [1:0] req_ready;

    wire [DATA_W-1:0] rd_data;
    wire              rd_ch;
    wire              rd_valid;
    reg               rd_ready;

    wire              adc_start;
    wire              adc_ch;
    wire [DATA_W-1:0] adc_data;
    wire              adc_valid;

    adc_sample_ctrl #(.DATA_W(DATA_W), .Q_DEPTH(8)) dut (
        .clk(clk), .rst(rst),
        .req_valid(req_valid), .req_ready(req_ready),
        .rd_data(rd_data), .rd_ch(rd_ch), .rd_valid(rd_valid), .rd_ready(rd_ready),
        .adc_start(adc_start), .adc_ch(adc_ch),
        .adc_data(adc_data), .adc_valid(adc_valid),
        .discard_count(), .deliver_count(), .fsm_state()
    );

    adc_model #(.DATA_W(DATA_W), .DELAY(4)) adc (
        .clk(clk), .rst(rst),
        .adc_start(adc_start), .adc_ch(adc_ch),
        .adc_data(adc_data), .adc_valid(adc_valid)
    );

    // Reader with configurable stall (same behavior as tb_sample).
    integer stall_cnt;
    always @(posedge clk) begin
        if (rst) begin
            rd_ready <= 1'b0; stall_cnt <= 0;
        end else begin
            rd_ready <= 1'b0;
            if (rd_valid) begin
                if (stall_cnt >= READER_STALL) begin
                    rd_ready <= 1'b1; stall_cnt <= 0;
                end else stall_cnt <= stall_cnt + 1;
            end else stall_cnt <= 0;
        end
    end

    task automatic send_n;
        input integer ch;
        input integer n;
        integer h;
        begin
            @(negedge clk);
            req_valid[ch] = 1'b1;
            for (h = 0; h < n; h = h + 1) begin
                @(posedge clk);
                while (req_ready[ch] !== 1'b1) @(posedge clk);
            end
            @(negedge clk);
            req_valid[ch] = 1'b0;
        end
    endtask

    // Flag set by the monitor when ch0's first delivery completes.
    reg ch0_first_delivered;

    initial begin
        if ($value$plusargs("adc_delay=%d", ADC_DELAY)) ;
        else ADC_DELAY = 4;
        if ($value$plusargs("reader_stall=%d", READER_STALL)) ;
        else READER_STALL = 2;

        $display("@@META scenario=asym adc_delay=%0d reader_stall=%0d",
                 ADC_DELAY, READER_STALL);

        rst = 1'b1;
        req_valid = 2'b00;
        stall_cnt = 0;
        ch0_first_delivered = 1'b0;

        repeat (4) @(posedge clk);
        @(negedge clk);
        rst = 1'b0;

        // ch0 bursts four requests immediately.
        send_n(0, CH0_N);

        // ch1 starts only after ch0's first sample has been delivered.
        wait (ch0_first_delivered === 1'b1);
        send_n(1, CH1_N);
    end

    initial begin
        #400000; // 4000 cycles watchdog
        $display("@@END result=TIMEOUT cyc=%0d", cyc);
        $finish;
    end

    //--------------------------------------------------------------------------
    // Monitor / trace (same protocol as tb_sample).
    //--------------------------------------------------------------------------
    integer cyc;
    integer n_ack0, n_ack1;
    integer n_deliv, n_deliv_ch0, n_deliv_ch1;
    integer n_disc_obs;
    integer cseq, open_seq, open_ch, open_disc;
    integer finish_ctr;
    reg finished;

    initial begin
        cyc = 0; n_ack0 = 0; n_ack1 = 0; n_deliv = 0;
        n_deliv_ch0 = 0; n_deliv_ch1 = 0; n_disc_obs = 0;
        cseq = 0; open_seq = 0; open_ch = 0; open_disc = 0;
        finish_ctr = 0; finished = 1'b0;
    end

    always @(posedge clk) begin
        cyc = cyc + 1;

        $display(
            "@@CYC c=%0d rst=%0d st=%0d v0=%0d r0=%0d v1=%0d r1=%0d dv=%0d dr=%0d dc=%0d dd=%03h as=%0d ac=%0d av=%0d ad=%03h a0=%0d s0=%0d a1=%0d s1=%0d dsc=%0d",
            cyc, rst, dut.fsm_state,
            req_valid[0], req_ready[0], req_valid[1], req_ready[1],
            rd_valid, rd_ready, rd_ch, rd_data,
            adc_start, adc_ch, adc_valid, adc_data,
            dut.acc0, dut.srv0, dut.acc1, dut.srv1, dut.discard_count
        );

        if (req_valid[0] && req_ready[0]) begin
            n_ack0 = n_ack0 + 1;
            $display("@@ACK ch=0 cyc=%0d n=%0d", cyc, n_ack0);
        end
        if (req_valid[1] && req_ready[1]) begin
            n_ack1 = n_ack1 + 1;
            $display("@@ACK ch=1 cyc=%0d n=%0d", cyc, n_ack1);
        end

        if (adc_start) begin
            cseq = cseq + 1;
            open_seq = cseq; open_ch = adc_ch;
            open_disc = (dut.fsm_state == 3'd1) ? 1 : 0;
            $display("@@CSTART seq=%0d ch=%0d cyc=%0d disc=%0d",
                     cseq, adc_ch, cyc, open_disc);
        end
        if (adc_valid) begin
            $display("@@CDONE seq=%0d ch=%0d cyc=%0d disc=%0d data=%03h",
                     open_seq, open_ch, cyc, open_disc, adc_data);
            if (open_disc) n_disc_obs = n_disc_obs + 1;
        end
        if (rd_valid && rd_ready) begin
            n_deliv = n_deliv + 1;
            if (rd_ch == 1'b0) begin
                n_deliv_ch0 = n_deliv_ch0 + 1;
                if (n_deliv_ch0 == 1) ch0_first_delivered = 1'b1;
            end else begin
                n_deliv_ch1 = n_deliv_ch1 + 1;
            end
            $display("@@DELIVER ch=%0d cyc=%0d data=%03h n=%0d",
                     rd_ch, cyc, rd_data, n_deliv);
        end

        if (n_deliv >= TOTAL) begin
            finish_ctr = finish_ctr + 1;
            if (finish_ctr >= 6 && !finished) begin
                finished = 1'b1;
                // Expected discard sequence for this traffic/order:
                //  ch0 first strobe (1); ch0->ch1 switch (2);
                //  ch1->ch0 (3); ch0->ch1 (4); ch1->ch0 (5).
                // The consecutive ch0 pair after ch0's first delivery is the
                // same channel and needs no discard.
                $display("@@CHECK name=asym_acks pass=%0d detail=ack0=%0d,ack1=%0d",
                         (n_ack0 == 4 && n_ack1 == 2) ? 1 : 0, n_ack0, n_ack1);
                $display("@@CHECK name=asym_deliveries pass=%0d detail=ch0=%0d,ch1=%0d",
                         (n_deliv_ch0 == 4 && n_deliv_ch1 == 2) ? 1 : 0,
                         n_deliv_ch0, n_deliv_ch1);
                $display("@@CHECK name=asym_discards_five pass=%0d detail=disc=%0d,dut=%0d",
                         (n_disc_obs == 5 && dut.discard_count == 16'd5) ? 1 : 0,
                         n_disc_obs, dut.discard_count);
                $display("@@CHECK name=asym_no_pending pass=%0d detail=a0s0=%0d/%0d,a1s1=%0d/%0d",
                         (dut.acc0 == dut.srv0 && dut.acc1 == dut.srv1) ? 1 : 0,
                         dut.acc0, dut.srv0, dut.acc1, dut.srv1);
                $display("@@END result=OK cyc=%0d ack0=%0d ack1=%0d deliv=%0d disc=%0d",
                         cyc, n_ack0, n_ack1, n_deliv, n_disc_obs);
                $finish;
            end
        end else begin
            finish_ctr = 0;
        end
    end

endmodule
