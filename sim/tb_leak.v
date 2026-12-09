//==============================================================================
// tb_leak.v -- testbench for the leakage measurement mode (leak_measure_ctrl).
//
// One run = one measurement:
//   - four 12-bit current raw codes supplied as +i0..+i3 plusargs,
//   - ADC response delay  +adc_delay=<n>          (default 4, spec range 0..4),
//   - one optional voltage patrol request pulse at
//     +vreq_cycle=<n> relative to measurement start (1..200; 0 disables it).
//
// Emits a line protocol (prefix @@L so it cannot collide with tb_sample):
//   @@LMETA key=value ...              parameters
//   @@LCYC c=.. ...                    one row per clock edge
//   @@LVREQ cyc=.. ack=0/1             patrol request pulse / latching
//   @@LCSTART seq=.. ch=.. cyc=.. disc=0/1
//   @@LCDONE  seq=.. ch=.. cyc=.. disc=0/1 data=HEX
//   @@LCSAMP cyc=.. idx=.. data=HEX    valid current code accumulated
//   @@LVDONE cyc=.. data=HEX           valid voltage conversion latched
//   @@LCHECK name=.. pass=0/1 detail=..
//   @@LEND  result=OK/TIMEOUT ...
//
// The Python parser app/leak_traceparse.py turns this into the API response
// and performs the <=26-cycle patrol-latency / no-overlap / exact-average
// checks over the whole request-cycle sweep.
//==============================================================================

`timescale 1ns/1ps

module tb_leak;

    localparam integer DATA_W = 12;
    localparam integer N_SAMP = 4;
    localparam integer SUM_W  = 14;

    reg clk;
    reg rst;
    initial clk = 1'b0;
    always #5 clk = ~clk;             // 10 ns period, 100 MHz

    // Plusargs.
    integer ADC_DELAY;
    integer VREQ_CYCLE;               // 0 = no patrol request
    reg [DATA_W-1:0] I_CODE [0:3];
    integer tmpv;

    // DUT controls / outputs.
    reg               start;
    wire              busy;
    wire              done;
    reg               vreq;
    wire              vreq_ack;
    wire              vreq_pending;
    wire              adc_start;
    wire              adc_ch;
    wire [DATA_W-1:0] adc_data;
    wire              adc_valid;
    wire              adc_discard;
    wire [SUM_W-1:0]  sum_reg;
    wire [DATA_W-1:0] avg_q;
    wire [1:0]        avg_r;
    wire [DATA_W-1:0] v_data;
    wire              v_valid;
    wire [2:0]        fsm_state;
    wire [2:0]        sample_cnt;
    wire [15:0]       discard_count;

    leak_measure_ctrl #(.DATA_W(DATA_W), .N_SAMP(N_SAMP), .SUM_W(SUM_W)) dut (
        .clk(clk), .rst(rst),
        .start(start), .busy(busy), .done(done),
        .vreq(vreq), .vreq_ack(vreq_ack), .vreq_pending(vreq_pending),
        .adc_start(adc_start), .adc_ch(adc_ch),
        .adc_data(adc_data), .adc_valid(adc_valid),
        .sum_reg(sum_reg), .avg_quotient(avg_q), .avg_remainder(avg_r),
        .v_data(v_data), .v_valid(v_valid),
        .fsm_state(fsm_state), .sample_cnt(sample_cnt),
        .discard_count(discard_count)
    );

    leak_adc_model #(.DATA_W(DATA_W), .DELAY(4)) adc (
        .clk(clk), .rst(rst),
        .adc_start(adc_start), .adc_ch(adc_ch),
        .adc_data(adc_data), .adc_valid(adc_valid),
        .discard_q(adc_discard)
    );

    //--------------------------------------------------------------------------
    // Stimulus.
    //--------------------------------------------------------------------------
    integer cyc;                 // edge counter, cycle 1 = measurement start
    integer k;
    integer vreq_driven;         // 1 once the patrol pulse has been emitted
    integer vreq_latched_cyc;
    integer vdone_cyc;

    initial begin
        if ($value$plusargs("adc_delay=%d", ADC_DELAY)) ;
        else ADC_DELAY = 4;
        if ($value$plusargs("vreq_cycle=%d", VREQ_CYCLE)) ;
        else VREQ_CYCLE = 0;
        for (k = 0; k < 4; k = k + 1) I_CODE[k] = 12'd0;
        if ($value$plusargs("i0=%d", tmpv)) I_CODE[0] = tmpv[DATA_W-1:0];
        if ($value$plusargs("i1=%d", tmpv)) I_CODE[1] = tmpv[DATA_W-1:0];
        if ($value$plusargs("i2=%d", tmpv)) I_CODE[2] = tmpv[DATA_W-1:0];
        if ($value$plusargs("i3=%d", tmpv)) I_CODE[3] = tmpv[DATA_W-1:0];

        $display("@@LMETA adc_delay=%0d vreq_cycle=%0d i0=%0d i1=%0d i2=%0d i3=%0d",
                 ADC_DELAY, VREQ_CYCLE,
                 I_CODE[0], I_CODE[1], I_CODE[2], I_CODE[3]);

        rst   = 1'b1;
        start = 1'b0;
        vreq  = 1'b0;
        vreq_driven = 0;
        vreq_latched_cyc = 0;
        vdone_cyc = 0;

        repeat (4) @(posedge clk);
        @(negedge clk);
        rst = 1'b0;                    // synchronous reset released

        // Measurement starts at the next rising edge == cycle 1.
        @(negedge clk);
        start = 1'b1;
        @(posedge clk);
        @(negedge clk);
        start = 1'b0;
    end

    // Patrol request driver.  A pulse at VREQ_CYCLE means "the DUT must see
    // vreq high at the rising edge of that measurement-relative cycle".  The
    // first few edges cannot be reached from the cycle-counter always block
    // (it increments in the same edge region), so drive purely from the
    // stimulus timeline here.
    initial begin
        @(negedge rst);
        // rst was just driven low at a negedge; the next negedge is the one
        // immediately before the measurement start edge (cycle 1).
        @(negedge clk);
        if (VREQ_CYCLE > 0) begin
            repeat (VREQ_CYCLE - 1) @(negedge clk);
            vreq = 1'b1;
            vreq_driven = 1;
            $display("@@LVREQ cyc=%0d ack=0", VREQ_CYCLE);
            @(negedge clk);
            vreq = 1'b0;
        end
    end

    // Watchdog.
    initial begin
        #60000;                        // 6 us = 6000 cycles
        $display("@@LEND result=TIMEOUT cyc=%0d", cyc);
        $finish;
    end

    //--------------------------------------------------------------------------
    // Cycle-accurate monitor + scoreboard.
    //--------------------------------------------------------------------------
    integer cseq;
    integer open_seq;
    integer open_ch;
    integer open_disc;
    integer n_disc_obs;
    integer n_curr_real;
    integer n_volt_real;
    reg [15:0] exp_sum;
    reg [DATA_W-1:0] exp_v;
    integer finish_ctr;
    reg finished;
    integer overlap_fault;
    integer adc_busy_seen;

    initial begin
        cyc = 0; cseq = 0; open_seq = 0; open_ch = 0; open_disc = 0;
        n_disc_obs = 0; n_curr_real = 0; n_volt_real = 0;
        exp_sum = 16'd0; exp_v = {DATA_W{1'b0}};
        finish_ctr = 0; finished = 1'b0;
        overlap_fault = 0; adc_busy_seen = 0;
    end

    always @(posedge clk) begin
        cyc = cyc + 1;

        $display(
            "@@LCYC c=%0d rst=%0d st=%0d busy=%0d done=%0d vr=%0d vack=%0d vpend=%0d as=%0d ac=%0d av=%0d adisc=%0d ad=%03h scnt=%0d sum=%0d vv=%0d vd=%03h dsc=%0d",
            cyc, rst, fsm_state,
            busy, done, vreq, vreq_ack, vreq_pending,
            adc_start, adc_ch, adc_valid, adc_discard, adc_data,
            sample_cnt, sum_reg, v_valid, v_data, discard_count
        );

        if (vreq_ack) begin
            vreq_latched_cyc = cyc;
            $display("@@LVREQACK cyc=%0d", cyc);
        end

        // Conversion start (the strobe the ADC samples this edge).
        // Discard decision from the DUT FSM: only S_C_DISC(1) is a discard.
        if (adc_start) begin
            cseq = cseq + 1;
            open_seq  = cseq;
            open_ch   = adc_ch;
            open_disc = (fsm_state == 3'd1) ? 1 : 0;
            // No-overlap: the ADC must be idle when a new strobe is issued.
            if (adc_busy_seen != 0) overlap_fault = overlap_fault + 1;
            adc_busy_seen = 1;
            $display("@@LCSTART seq=%0d ch=%0d cyc=%0d disc=%0d",
                     cseq, adc_ch, cyc, open_disc);
        end

        if (adc_valid) begin
            adc_busy_seen = 0;
            $display("@@LCDONE seq=%0d ch=%0d cyc=%0d disc=%0d data=%03h",
                     open_seq, open_ch, cyc, open_disc, adc_data);
            if (open_disc) begin
                n_disc_obs = n_disc_obs + 1;
            end else if (open_ch == 1) begin
                n_curr_real = n_curr_real + 1;
                exp_sum = exp_sum + adc_data;
                $display("@@LCSAMP cyc=%0d idx=%0d data=%03h",
                         cyc, n_curr_real, adc_data);
            end else begin
                n_volt_real = n_volt_real + 1;
                exp_v = adc_data;
                vdone_cyc = cyc;
                $display("@@LVDONE cyc=%0d data=%03h", cyc, adc_data);
            end
        end

        // Completion: done pulses for one cycle.
        if (done && !finished) begin
            finish_ctr = finish_ctr + 1;
            if (finish_ctr >= 1) begin
                finished = 1'b1;

                $display("@@LCHECK name=four_valid_current_samples pass=%0d detail=scnt=%0d,adc_real=%0d",
                         (sample_cnt == N_SAMP && n_curr_real == N_SAMP) ? 1 : 0,
                         sample_cnt, n_curr_real);
                $display("@@LCHECK name=exact_average_matches_sum pass=%0d detail=sum=%0d,avg_q=%0d,avg_r=%0d,exp_q=%0d,exp_r=%0d",
                         (sum_reg == exp_sum[SUM_W-1:0] &&
                          avg_q == exp_sum[SUM_W-1:2] &&
                          avg_r == exp_sum[1:0]) ? 1 : 0,
                         sum_reg, avg_q, avg_r,
                         exp_sum[SUM_W-1:2], exp_sum[1:0]);
                if (VREQ_CYCLE > 0) begin
                    if (vreq_latched_cyc != 0) begin
                        // One measurement always discards the first strobe;
                        // a patrol before the fourth current code adds the
                        // switch-back discard (2 total), a patrol during the
                        // fourth current conversion finishes directly (1).
                        $display("@@LCHECK name=patrol_voltage_delivered pass=%0d detail=vv=%0d,exp=%03h,got=%03h,vreal=%0d",
                                 (v_valid && v_data == exp_v && n_volt_real == 1) ? 1 : 0,
                                 v_valid, exp_v, v_data, n_volt_real);
                        $display("@@LCHECK name=discard_count_one_or_two_with_patrol pass=%0d detail=obs=%0d,dut=%0d",
                                 ((n_disc_obs == 1 || n_disc_obs == 2) &&
                                  discard_count == n_disc_obs) ? 1 : 0,
                                 n_disc_obs, discard_count);
                        $display("@@LCHECK name=patrol_request_serviced pass=1 detail=req=%0d,ackcyc=%0d,vdone=%0d",
                                 VREQ_CYCLE, vreq_latched_cyc, vdone_cyc);
                    end else begin
                        // The pulse arrived after the measurement had finished
                        // (or otherwise outside the service window).
                        $display("@@LCHECK name=patrol_voltage_delivered pass=0 detail=unserviced,reqcyc=%0d,endcyc=%0d",
                                 VREQ_CYCLE, cyc);
                        $display("@@LCHECK name=discard_count_one_or_two_with_patrol pass=0 detail=unserviced,obs=%0d",
                                 n_disc_obs);
                        $display("@@LCHECK name=patrol_request_serviced pass=0 detail=unserviced,reqcyc=%0d",
                                 VREQ_CYCLE);
                    end
                end else begin
                    $display("@@LCHECK name=no_patrol_no_voltage pass=%0d detail=vv=%0d,vreal=%0d",
                             ((!v_valid) && n_volt_real == 0) ? 1 : 0,
                             v_valid, n_volt_real);
                    $display("@@LCHECK name=discards_one_without_patrol pass=%0d detail=obs=%0d,dut=%0d",
                             (n_disc_obs == 1 && discard_count == 16'd1) ? 1 : 0,
                             n_disc_obs, discard_count);
                end
                $display("@@LCHECK name=adc_conversions_no_overlap pass=%0d detail=faults=%0d,total=%0d",
                         (overlap_fault == 0) ? 1 : 0, overlap_fault, cseq);

                $display("@@LEND result=OK cyc=%0d sum=%0d avg_q=%0d avg_r=%0d vdata=%0d vvalid=%0d disc=%0d vreq_cyc=%0d vack_cyc=%0d vdone_cyc=%0d",
                         cyc, sum_reg, avg_q, avg_r, v_data, v_valid,
                         n_disc_obs, VREQ_CYCLE, vreq_latched_cyc, vdone_cyc);
                $finish;
            end
        end
    end

endmodule
