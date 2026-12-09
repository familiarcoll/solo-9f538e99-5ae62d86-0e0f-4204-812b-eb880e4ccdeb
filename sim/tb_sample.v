//==============================================================================
// tb_sample.v -- the repository sample run by the FastAPI service.
//
// Traffic: each of the two channels (ch0 voltage, ch1 current) continuously
// requests exactly two samples.  Both requesters start together after reset.
//
// Runtime parameters (vvp plusargs, passed by scripts/run_simulation.py):
//   +adc_delay=<n>      ADC model response delay in clock cycles (default 4)
//   +reader_stall=<n>   reader back-pressure stall per delivery (default 2)
//
// The testbench emits a deterministic line protocol on stdout:
//   @@META ...                         run parameters
//   @@CYC  c=.. rst=.. st=.. ...      one row per clock edge (full trace)
//   @@ACK  ch=.. cyc=.. n=..          request handshake
//   @@CSTART seq=.. ch=.. cyc=.. disc=0/1
//   @@CDONE  seq=.. ch=.. cyc=.. disc=0/1 data=HEX
//   @@DELIVER ch=.. cyc=.. data=HEX n=..
//   @@CHECK name=.. pass=0/1 ...
//   @@END  result=OK/TIMEOUT ...
//
// The Python runner parses these lines into the JSON response returned by the
// FastAPI endpoint.
//==============================================================================

`timescale 1ns/1ps

module tb_sample;

    localparam integer DATA_W = 12;
    localparam integer N_REQ  = 2;     // each channel requests two samples

    // Clock / reset.
    reg clk;
    reg rst;
    initial clk = 1'b0;
    always #5 clk = ~clk;              // 10 ns period -> 100 MHz

    // Parameters from plusargs.
    integer ADC_DELAY;
    integer READER_STALL;

    // Request drivers.
    reg [1:0] req_valid;
    wire [1:0] req_ready;

    // Reader interface.
    wire [DATA_W-1:0] rd_data;
    wire              rd_ch;
    wire              rd_valid;
    reg               rd_ready;

    // ADC interface.
    wire              adc_start;
    wire              adc_ch;
    wire [DATA_W-1:0] adc_data;
    wire              adc_valid;

    //--------------------------------------------------------------------------
    // DUT + ADC model.
    //--------------------------------------------------------------------------
    adc_sample_ctrl #(.DATA_W(DATA_W), .Q_DEPTH(4)) dut (
        .clk(clk),
        .rst(rst),
        .req_valid(req_valid),
        .req_ready(req_ready),
        .rd_data(rd_data),
        .rd_ch(rd_ch),
        .rd_valid(rd_valid),
        .rd_ready(rd_ready),
        .adc_start(adc_start),
        .adc_ch(adc_ch),
        .adc_data(adc_data),
        .adc_valid(adc_valid),
        .discard_count(),
        .deliver_count(),
        .fsm_state()
    );

    adc_model #(.DATA_W(DATA_W), .DELAY(4)) adc (
        .clk(clk),
        .rst(rst),
        .adc_start(adc_start),
        .adc_ch(adc_ch),
        .adc_data(adc_data),
        .adc_valid(adc_valid)
    );

    //--------------------------------------------------------------------------
    // Reader: after a valid reading appears, wait READER_STALL cycles, then
    // assert rd_ready for one cycle (the handshake).
    //--------------------------------------------------------------------------
    integer stall_cnt;
    always @(posedge clk) begin
        if (rst) begin
            rd_ready  <= 1'b0;
            stall_cnt <= 0;
        end else begin
            rd_ready  <= 1'b0;
            if (rd_valid) begin
                if (stall_cnt >= READER_STALL) begin
                    rd_ready  <= 1'b1;
                    stall_cnt <= 0;
                end else begin
                    stall_cnt <= stall_cnt + 1;
                end
            end else begin
                stall_cnt <= 0;
            end
        end
    end

    //--------------------------------------------------------------------------
    // Request driver: present valid and hold it until n handshakes occur
    // (back-to-back requests, no bubble between the two beats).
    //--------------------------------------------------------------------------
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

    //--------------------------------------------------------------------------
    // Stimulus.
    //--------------------------------------------------------------------------
    initial begin
        if ($value$plusargs("adc_delay=%d", ADC_DELAY)) ;
        else ADC_DELAY = 4;
        if ($value$plusargs("reader_stall=%d", READER_STALL)) ;
        else READER_STALL = 2;

        $display("@@META adc_delay=%0d reader_stall=%0d n_req=%0d",
                 ADC_DELAY, READER_STALL, N_REQ);

        rst       = 1'b1;
        req_valid = 2'b00;
        stall_cnt = 0;

        repeat (4) @(posedge clk);
        @(negedge clk);
        rst = 1'b0;                       // synchronous reset released

        // Both channels request two samples, in parallel.
        fork
            send_n(0, N_REQ);
            send_n(1, N_REQ);
        join

        // The monitor finishes the simulation after all deliveries.
    end

    // Watchdog: never hang the service.
    initial begin
        #200000;                          // 20 us = 2000 cycles
        $display("@@END result=TIMEOUT cyc=%0d", cyc);
        $finish;
    end

    //--------------------------------------------------------------------------
    // Cycle-accurate trace monitor + end-of-simulation checks.
    // Samples signal values in the active region of each posedge, i.e. the
    // values participating in that edge's handshake.
    //--------------------------------------------------------------------------
    integer cyc;
    integer n_ack0, n_ack1;
    integer n_deliv;
    integer n_disc_obs;
    integer cseq;
    integer open_seq;
    integer open_ch;
    integer open_disc;
    integer finish_ctr;
    reg     finished;

    initial begin
        cyc = 0; n_ack0 = 0; n_ack1 = 0; n_deliv = 0;
        n_disc_obs = 0; cseq = 0; open_seq = 0; open_ch = 0;
        open_disc = 0; finish_ctr = 0; finished = 1'b0;
    end

    always @(posedge clk) begin
        cyc = cyc + 1;

        $display(
            "@@CYC c=%0d rst=%0d st=%0d v0=%0d r0=%0d v1=%0d r1=%0d dv=%0d dr=%0d dc=%0d dd=%03h as=%0d ac=%0d av=%0d ad=%03h a0=%0d s0=%0d a1=%0d s1=%0d dsc=%0d",
            cyc, rst, dut.fsm_state,
            req_valid[0], req_ready[0],
            req_valid[1], req_ready[1],
            rd_valid, rd_ready, rd_ch, rd_data,
            adc_start, adc_ch, adc_valid, adc_data,
            dut.acc0, dut.srv0, dut.acc1, dut.srv1,
            dut.discard_count
        );

        // Request handshakes.
        if (req_valid[0] && req_ready[0]) begin
            n_ack0 = n_ack0 + 1;
            $display("@@ACK ch=0 cyc=%0d n=%0d", cyc, n_ack0);
        end
        if (req_valid[1] && req_ready[1]) begin
            n_ack1 = n_ack1 + 1;
            $display("@@ACK ch=1 cyc=%0d n=%0d", cyc, n_ack1);
        end

        // Conversion start (the strobe edge the ADC samples).
        if (adc_start) begin
            cseq = cseq + 1;
            open_seq  = cseq;
            open_ch   = adc_ch;
            open_disc = (dut.fsm_state == 3'd1) ? 1 : 0;
            $display("@@CSTART seq=%0d ch=%0d cyc=%0d disc=%0d",
                     cseq, adc_ch, cyc, open_disc);
        end

        // Conversion result.
        if (adc_valid) begin
            $display("@@CDONE seq=%0d ch=%0d cyc=%0d disc=%0d data=%03h",
                     open_seq, open_ch, cyc, open_disc, adc_data);
            if (open_disc) n_disc_obs = n_disc_obs + 1;
        end

        // Read/delivery handshake.
        if (rd_valid && rd_ready) begin
            n_deliv = n_deliv + 1;
            $display("@@DELIVER ch=%0d cyc=%0d data=%03h n=%0d",
                     rd_ch, cyc, rd_data, n_deliv);
        end

        // End sequence: a few cycles after the fourth delivery, report checks.
        if (n_deliv >= N_REQ * 2) begin
            finish_ctr = finish_ctr + 1;
            if (finish_ctr >= 6 && !finished) begin
                finished = 1'b1;
                $display("@@CHECK name=ack_each_channel_2 pass=%0d detail=ack0=%0d,ack1=%0d",
                         (n_ack0 == 2 && n_ack1 == 2) ? 1 : 0, n_ack0, n_ack1);
                $display("@@CHECK name=four_deliveries pass=%0d detail=deliv=%0d",
                         (n_deliv == 4) ? 1 : 0, n_deliv);
                $display("@@CHECK name=four_discards pass=%0d detail=disc_obs=%0d,dut_disc=%0d",
                         (n_disc_obs == 4 && dut.discard_count == 16'd4) ? 1 : 0,
                         n_disc_obs, dut.discard_count);
                $display("@@CHECK name=no_pending_queues pass=%0d detail=a0s0=%0d/%0d,a1s1=%0d/%0d",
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
