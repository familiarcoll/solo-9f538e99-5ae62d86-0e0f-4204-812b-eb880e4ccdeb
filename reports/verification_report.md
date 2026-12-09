# 关键场景实测结果（scripts/verify_scenarios.py 生成）

运行时间（UTC）：2026-12-08T16:26:47.532282+00:00

## 1. 随仓样例参数矩阵（两路各请求两笔）

| 场景 | adc_delay | reader_stall | 总拍数 | 弃样 | 交付 ch0/ch1 | ch0 首笔提出→交付 | ch1 首笔提出→交付 | 公平性最大他路交付 | 全部检查 |
|---|---:|---:|---:|---:|---|---:|---:|---:|:---:|
| default | 4 | 2 | 79 | 4 | 2/2 | 17 | 34 | 2 | PASS |
| fast_zero | 0 | 0 | 47 | 4 | 2/2 | 9 | 18 | 2 | PASS |
| delay1_stall0 | 1 | 0 | 47 | 4 | 2/2 | 9 | 18 | 2 | PASS |
| small | 3 | 1 | 67 | 4 | 2/2 | 14 | 28 | 2 | PASS |
| medium | 10 | 5 | 139 | 4 | 2/2 | 32 | 64 | 2 | PASS |
| long | 50 | 20 | 519 | 4 | 2/2 | 127 | 254 | 2 | PASS |
| very_long | 100 | 100 | 1239 | 4 | 2/2 | 307 | 614 | 2 | PASS |

## 2. 非对称压测（ch0 连续 4 笔，ch1 在 ch0 首笔交付后请求 2 笔）

- 总拍数：107
- 弃样总数：5（首次选通 1 + 换路 4；ch0 连续同路的第 2 笔不产生弃样）
- 交付：ch0=4，ch1=2
- 公平性：pass=True，最大他路交付数=2（上限 2）

## 3. Yosys 综合与锁存器检查

- `scripts/synth_check.sh` 退出码：0
- 无 `$latch`/`$_DLATCH_*` 单元：True
- `check` 报告问题数为 0：True
- 综合网表：`reports/adc_sample_ctrl_synth.v`，日志：`reports/yosys_synth.log`

## 结论

**overall_pass = True**
