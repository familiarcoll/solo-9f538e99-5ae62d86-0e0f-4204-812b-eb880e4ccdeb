# 电池测试台 · 双路 12 位 ADC 采样控制器

用**可综合 Verilog** 实现的单时钟、同步复位采样控制器：一颗 12 位 ADC 分时测量
电压（ch0）与电流（ch1），两路经 ready/valid 提出采样请求；ADC 一次只做一笔
转换且回报可延迟；复位后首次选通与每次换路的首笔转换结果丢弃；每个受理请求恰好
交付一笔有效读数；读数/通道号/valid 保持到读端握手；并满足
**“一路从提出请求到交付下一笔样本期间，另一路最多交付两笔”** 的调度公平性约束。

另含**漏电测量模式**（`leak_measure_ctrl`）：一笔测量采集四个有效电流原码并
给出**精确平均值**（商 + 余数/4），测量中可插入单笔电压巡检，已取得的电流
样本照常计入平均；ADC 回报延时 0..4 时，从巡检请求提出到取得有效电压值
**最多 26 拍**（实测最坏 23 拍）。

配套 **FastAPI** 服务：在 `/docs` 页面设置 `adc_delay`（ADC 回报延时）与
`reader_stall`（读端停顿），提交后用 **Icarus Verilog** 编译运行随仓样例
`sim/tb_sample.v`（两路各连续请求两笔），返回逐拍握手、转换记录、各路首笔请求
提出→交付拍数与总弃样数；漏电模式经 `POST /api/leak/run` 提交四个电流原码、
ADC 延时与巡检请求拍，返回均值、电压原码与逐拍转换/握手/弃样记录。可用
**Docker Compose** 一键启动，并用 **Yosys** 完成综合与意外锁存器检查。

---

## 1. 目录结构

```
.
├── rtl/
│   ├── adc_sample_ctrl.v      # 可综合采样控制器（单时钟/同步复位，无锁存器）
│   └── leak_measure_ctrl.v    # 漏电测量模式：四笔电流原码精确平均 + 电压巡检
├── sim/
│   ├── adc_model.v            # 延迟可配的 12 位 ADC 行为模型（仅仿真）
│   ├── leak_adc_model.v       # 漏电模式 ADC：电流原码由 plusarg 注入
│   ├── tb_sample.v            # 随仓样例：两路各连续请求 2 笔 + 逐拍轨迹
│   ├── tb_asym.v              # 关键场景：非对称流量（ch0×4，ch1×2 滞后）
│   ├── tb_leak.v              # 漏电模式：四原码 + 单笔巡检，@@L 行协议
│   └── run_sample.sh          # 命令行直接跑样例：run_sample.sh [delay] [stall]
├── app/                       # FastAPI 服务
│   ├── main.py                # 路由：/docs、POST /api/run、POST /api/leak/run、/api/health
│   ├── models.py              # 请求参数模型（中文说明 + 范围校验）
│   ├── sim_runner.py          # 原模式：定位 iverilog/vvp、编译、运行、计时
│   ├── leak_sim_runner.py     # 漏电模式编译运行（同一工具解析路径）
│   ├── traceparse.py          # 解析 @@ 行协议 → 结构化 JSON + 公平性/完整性核对
│   └── leak_traceparse.py     # 解析 @@L 行协议 → 均值/巡检延迟/弃样核对
├── yosys/
│   ├── synth_check.ys         # 原模块 read_verilog → synth → check → stat
│   └── leak_synth_check.ys    # 漏电模块同款综合流程
├── scripts/
│   ├── synth_check.sh         # 跑 Yosys（两个模块）并调用锁存器判定
│   ├── check_latches.py      # 解析日志：$latch/$_DLATCH_* 与 latch inferred
│   ├── verify_scenarios.py   # 原模式场景矩阵 + 非对称 + 综合检查，出报告
│   ├── verify_leak_scenarios.py # 漏电模式 0..4 延时 × 巡检拍扫描 + 26 拍预算核对
│   └── serve_local.sh        # 非 Docker 方式启动 API（自动接入 .tools 本地工具链）
├── reports/                   # 实测产物（场景 JSON/Markdown、默认响应、综合日志/网表）
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── Makefile
├── README.md
└── DELIVERY.md                # 交付说明：做了什么 / 实测结果 / 待补项
```

## 2. RTL 接口与行为

`rtl/adc_sample_ctrl.v`，参数 `DATA_W=12`、`Q_DEPTH=4`（每路计数队列深度）。

| 端口 | 方向 | 含义 |
|---|---|---|
| `clk` / `rst` | in | 单时钟；`rst` 为**同步高有效**复位 |
| `req_valid[1:0]` | in | 两路请求 valid，bit0=电压 ch0，bit1=电流 ch1 |
| `req_ready[1:0]` | out | 两路请求 ready；`valid & ready` 同拍即受理 |
| `rd_data[11:0]` | out reg | 交付读数，握手前保持 |
| `rd_ch` | out reg | 读数通道号（0/1），握手前保持 |
| `rd_valid` | out reg | 有效读数标志，握手前保持 |
| `rd_ready` | in | 读端握手；可为任意周期反压（停顿） |
| `adc_start` | out reg | ADC 启动 strobe（单拍脉冲） |
| `adc_ch` | out reg | ADC 通道选通 |
| `adc_data[11:0]` | in | ADC 转换结果（可在启动后任意拍返回） |
| `adc_valid` | in | ADC 结果有效脉冲 |
| `discard_count` / `deliver_count` / `fsm_state` | out reg | 弃样数 / 交付数 / FSM 状态观测 |

FSM：`IDLE → WAIT_DISC（弃笔转换）→ WAIT_CONV（正式转换）→ OUT（保持读数等握手）→ IDLE`。

关键规则的实现：

- **弃样判定**：IDLE 选中通道时用当前寄存器值判断
  `need_discard = !ever_started || (pick_ch != last_start_ch)`。
  命中则先跑一笔丢弃转换，`adc_valid` 返回后 `discard_count++` 并立刻对**同一通道**
  启动正式转换；因此每个受理请求恰好对应一笔正式转换与一次交付。
- **每请求恰好一笔交付**：每路用 `acc[c]`（受理计数）与 `srv[c]`（调度计数）
  两个独立计数器记账，`pending = acc - srv`；调度消费一笔 `srv++`，正式结果进入
  输出寄存器，读握手后 `deliver_count++`。仿真结束时 `acc==srv` 且交付数=受理数。
- **valid/数据/通道保持**：正式转换完成才置 `rd_valid=1` 并锁存 `rd_data/rd_ch`；
  只有 `rd_ready` 握手当拍才清零，期间不启动会覆盖输出的新交付（流水线在输出侧
  串行化），天然满足保持要求并正确响应读端停顿。
- **公平调度**：严格 round-robin 指针 `rr_ptr`，每次交付握手后翻到另一路；
  IDLE 优先选指针所指且有 pending 的通道，否则选另一路。两路都有积压时严格交替，
  实测规范样例中最紧的一个请求区间内另一路恰好交付 **2** 笔（上限），全部核对通过。
- **无锁存器**：单一 `always @(posedge clk)`，复位分支与每个 FSM 分支都对所有
  寄存器赋值；组合仲裁块有完整默认值。Yosys 综合仅得到门电路与边沿触发
  `$_SDFF*`，无 `$_DLATCH_*`/`$latch`（见 `reports/yosys_synth.log`）。

## 3. 快速开始（Docker Compose，推荐）

```bash
docker compose up --build
# 服务启动后打开：
#   http://localhost:8000/docs        # Swagger UI，可直接填参数提交
#   http://localhost:8000/            # 中文简易表单页
#   http://localhost:8000/api/health  # 健康检查 + 工具版本
```

在 `/docs` 中执行 **POST /api/run**，请求体示例：

```json
{ "adc_delay": 6, "reader_stall": 3 }
```

- `adc_delay`：ADC 回报延时（时钟拍，0..200，默认 4）。
- `reader_stall`：读端每次交付前的停顿（时钟拍，0..200，默认 2）。

也可以用 curl / GET：

```bash
curl -s -X POST http://localhost:8000/api/run \
  -H 'Content-Type: application/json' \
  -d '{"adc_delay": 6, "reader_stall": 3}' | python3 -m json.tool

curl -s 'http://localhost:8000/api/run?adc_delay=6&reader_stall=3'
```

容器内同样可以跑完整关键场景套件：

```bash
docker compose run --rm adc-bench-api python3 scripts/verify_scenarios.py
```

> 镜像基于 `python:3.11-slim-bookworm`，通过 apt 安装 `iverilog`、`yosys`、
> `berkeley-abc`，并 `pip install -r requirements.txt`（FastAPI 0.115.6 /
> Uvicorn 0.34.0 / Pydantic 2.10.4，均为本机实测版本）。

## 4. 非 Docker 本地运行

需要 Icarus Verilog（`iverilog`/`vvp`）与 Python 3.11 + FastAPI 栈。
本仓库构建沙箱内没有系统级 EDA 工具，已用 Debian bookworm 官方包解压到
`.tools/eda`（Icarus 11.0、Yosys 0.23、berkeley-abc），并用 PyPI wheel 把
FastAPI 栈装到 `.tools/pylibs`；`scripts/serve_local.sh` 与 `Makefile` 会自动
接入这些路径（`.tools/` 不入库、不进镜像）。

```bash
make api                 # 等价于 bash scripts/serve_local.sh → :8000/docs
bash sim/run_sample.sh 4 2     # 直接命令行跑样例，打印 @@ 轨迹
make verify              # 关键场景矩阵 + 非对称 + Yosys 锁存检查，写 reports/
make synth               # 仅 Yosys 综合 + 锁存判定
```

## 5. API 返回内容（字段对照需求）

`POST /api/run` 返回（默认参数实测，完整样例见
`reports/sample_default_response.json`）：

- `cycle_trace[]`：**逐拍**记录。每拍含 `cycle`、`reset`、`fsm_state(_name)`、
  两路 `request{valid,ready,handshake}`、`read{valid,ready,handshake,channel,
  data_hex,data_dec}`、`adc{start,channel,valid,data}` 与计数器
  `counters{acc,served,discard_count}`。
- `handshakes.request[]`：每次请求受理 `{cycle,channel,beat}`；
  `handshakes.read[]`：每次交付握手 `{cycle,channel,data_hex,data_dec,delivery_beat}`。
- `conversions[]`：**转换记录** `{seq,channel,start_cycle,done_cycle,
  latency_cycles,discarded,data_hex,data_dec}`（弃笔 `discarded=true`）。
- `summary.first_request_latency.ch0/ch1`：各路**首笔请求**
  `request_issue_cycle`（首次 valid 拍）、`request_accept_cycle`（握手拍）、
  `first_delivery_cycle`、以及 `latency_issue_to_deliver_cycles`（题目要求的拍数）。
- `summary.discarded_total`：**总弃样数**（规范样例恒为 4）。
- `summary.fairness`：逐请求配对核对 `per_request_pairs[]`（每个请求 beat 到其
  配对交付区间内另一路交付数，上限 2）、`first_request_view`、`max_other_deliveries`、
  `pass`。
- `summary.checks[]`：TB 自检 + Python 侧公平性/数据完整性/结束标记核对。
- `toolchain`：iverilog/vvp 版本、编译/运行命令、警告、耗时。

### 默认参数（delay=4, stall=2）实测时序

| 事件 | 拍 |
|---|---:|
| ch0/ch1 首笔请求提出并受理 | 6 |
| ch0 弃笔转换（复位后首次选通） | start 8 → done 13 |
| ch0 正式转换 / ch0 第 1 笔交付（数据 4D2） | start 14 → done 19 → **交付 23** |
| ch1 弃笔（换路）/ 正式 / ch1 第 1 笔交付（9D4） | 25 / 31 / **40** |
| ch0 弃笔（换路）/ 正式 / ch0 第 2 笔交付（516） | 42 / 48 / **57** |
| ch1 弃笔（换路）/ 正式 / ch1 第 2 笔交付（A48） | 59 / 65 / **74** |
| 仿真结束 | 79 |

- 各路首笔提出→交付：**ch0 = 23−6 = 17 拍；ch1 = 40−6 = 34 拍**。
- 总弃样 **4**（首次选通 1 + 三次换路各 1），总转换 8（4 弃 + 4 正式），交付 4。
- 公平性最紧区间：ch1 第 2 笔请求（受理拍 7）→ ch1 第 2 笔交付（拍 74）之间，
  ch0 交付 2 笔（拍 23、57）= 上限 **2**，判定通过。

参数只改变时序不改变顺序/计数：`(delay,stall)` 从 `(0,0)` 到 `(100,100)` 的
矩阵中弃样恒为 4、交付恒为 2/2、公平性最大他路交付恒为 2，首笔延迟随参数单调
增大（ch0 9→307 拍，ch1 18→614 拍）。完整表格见
[`reports/verification_report.md`](reports/verification_report.md)。

## 6. 仿真轨迹行协议

TB 在每个时钟沿（active region，即该沿实际参与握手的信号值）输出：

```
@@META adc_delay=4 reader_stall=2 n_req=2
@@CYC c=79 rst=0 st=0 v0=0 r0=1 ... dsc=4
@@ACK ch=0 cyc=6 n=1
@@CSTART seq=1 ch=0 cyc=8 disc=1
@@CDONE  seq=1 ch=0 cyc=13 disc=1 data=4c1
@@DELIVER ch=0 cyc=23 data=4d2 n=1
@@CHECK name=four_discards pass=1 detail=...
@@END result=OK cyc=79 ...
```

`app/traceparse.py` 即按此协议解析；新增场景只要复用同一协议即可被 API/脚本复用。

## 7. 验证与综合

- `python3 scripts/verify_scenarios.py`：7 组时序矩阵 + 非对称场景 + Yosys 检查，
  全部断言通过时退出码 0，产物写入 `reports/scenario_results.json` 与
  `reports/verification_report.md`。
- `bash scripts/synth_check.sh`：Yosys 0.23 `synth`（含 ABC）+ `check`，
  日志 `reports/yosys_synth.log`，网表 `reports/adc_sample_ctrl_synth.v`；
  `scripts/check_latches.py` 对日志做锁存器判定。已用故意写的组合不完整赋值
  （`always @(*) if(en) q=d;`）做负对照，检查器能正确报出 `$_DLATCH_P_` 并失败。
- 本设计综合结果：378 个单元，其中 84 个 `$_SDFFE_PP0P_` + 1 个 `$_SDFF_PP0_`
  （同步复位/使能触发器），**0 个锁存器单元**，`check` 报告 0 problems。

- `bash scripts/synth_check.sh`：Yosys 0.23 `synth`（含 ABC）+ `check`，
  依次综合 `adc_sample_ctrl.v`（日志 `reports/yosys_synth.log`、网表
  `reports/adc_sample_ctrl_synth.v`）与 `leak_measure_ctrl.v`（日志
  `reports/leak_yosys_synth.log`、网表 `reports/leak_measure_ctrl_synth.v`）；
  `scripts/check_latches.py` 对两份日志做锁存器判定。已用故意写的组合不完整赋值
  （`always @(*) if(en) q=d;`）做负对照，检查器能正确报出 `$_DLATCH_P_` 并失败。
- 原模块综合结果：378 个单元，其中 84 个 `$_SDFFE_PP0P_` + 1 个 `$_SDFF_PP0_`
  （同步复位/使能触发器），**0 个锁存器单元**，`check` 报告 0 problems。
- 漏电模块综合结果：322 个单元，仅 `$_SDFFE_PP0P_ ×52`、`$_SDFFE_PP1P_ ×1`、
  `$_SDFF_PP0_ ×3` 边沿触发器，**0 个锁存器单元**，`check` 报告 0 problems。

## 8. 漏电测量模式（四笔电流原码精确平均）

`rtl/leak_measure_ctrl.v` 是与原控制器并列的独立可综合模块，复用同一颗单笔
ADC，专用接口为 `start/busy/done`、巡检 `vreq/vreq_ack/vreq_pending`、结果
`sum_reg/avg_quotient/avg_remainder/v_data/v_valid`。行为要点：

- 一笔测量恰好累积 **4 笔有效电流（ch1）原码**，14 位 `sum_reg` 求和后输出
  精确平均 `avg_quotient = floor(sum/4)`、`avg_remainder = sum mod 4`
  （即 `商 + 余数/4`，全 4095 时 sum=16380 不溢出）。
- ADC 转换**不重叠**：每次启动都在上一笔 `adc_valid` 之后。
- 测量首次选通的电流转换丢弃；巡检回到电流后的首个电流转换（换路）丢弃；
  电压通道每次测量只选通一次、其单笔转换即有效。弃样在 `conversions[].discarded`
  与 `summary.discarded_total` 中标出（无巡检 1 笔，带巡检 1 或 2 笔）。
- 巡检请求可在测量中**任意拍**到达，当前转换结束的边界才换路，**已取得的电流
  样本全部保留并计入平均**；每笔测量最多受理一次巡检。第 4 个电流转换期间到达
  的巡检仍先服务，电压有效后直接结束。
- 晚于测量结束的巡检请求不会被静默吞掉：响应 `patrol.serviced=false` 且
  `patrol.note` 说明 unserviced。

### 8.1 接口

```bash
# POST（主接口，别名 /leak/run）
curl -s -X POST http://localhost:8000/api/leak/run \
  -H 'Content-Type: application/json' \
  -d '{"current_codes":[100,200,300,400],"adc_delay":4,"patrol_request_cycle":12}'

# GET 便捷方式（省略 patrol_request_cycle 即不巡检）
curl -s 'http://localhost:8000/api/leak/run?i0=100&i1=200&i2=300&i3=400&adc_delay=4'
```

请求字段：`current_codes` 为恰好 4 个 0..4095 的 12 位原码；`adc_delay` 限定
0..4（默认 4）；`patrol_request_cycle` 为相对测量开始（cycle 1 = 启动沿）的
巡检请求拍，1..200，可空。越界/个数不符由 Pydantic 返回 422。

响应关键字段：

- `result.average`：`quotient`、`remainder`、`exact_value`（"q + r/4"）、
  `average_x4`（=sum）；`result.voltage_raw`：巡检电压原码（无则 null）。
- `patrol`：`request_cycle/latch_cycle/valid_cycle`、
  `latency_request_to_valid_cycles`、`budget_cycles=26`、`within_budget`、`note`。
- `conversions[]`：逐笔 `{seq,channel,start_cycle,done_cycle,latency_cycles,
  discarded,data_hex,data_dec}`；`current_samples[]`：四笔有效电流原码及采集拍。
- `handshakes{}`：巡检请求/锁存、每笔 ADC start/valid、电压有效事件。
- `cycle_trace[]`：逐拍 FSM 状态、巡检握手、ADC 信号、累加器、弃样计数。

### 8.2 26 拍预算实测（adc_delay 0..4）

`python3 scripts/verify_leak_scenarios.py`（或 `make verify-leak`）扫描每个延时
下请求拍 1..60 的全部服务窗口，断言「巡检请求提出 → 有效电压值」不超过 26 拍：

| adc_delay | 最坏延迟（拍） | 首个未受理拍 | 预算 26 |
|---:|---:|---:|:---:|
| 0 | 14 | 16 | PASS |
| 1 | 14 | 16 | PASS |
| 2 | 17 | 21 | PASS |
| 3 | 20 | 26 | PASS |
| 4 | 23 | 31 | PASS |

全局最坏 **23 拍**；另含全 0/全 4095/余数情形与 20 组随机码的精确平均核对、
转换不重叠核对、迟到巡检标注与 Yosys 锁存器检查，共 1031 项断言全 PASS，
产物见 `reports/leak_verification_report.md`、`reports/leak_scenario_results.json`、
`reports/leak_sample_response.json`。命令行直接跑：`make sim-leak VC=12`。

## 9. 已知边界

- API 参数范围限制为 0..200；TB 内置 2000 拍看门狗（极端组合
  delay=100/stall=100 实测 1239 拍，余量充足）。漏电模式 `adc_delay` 按规范
  限定 0..4、巡检请求拍 1..200，TB 看门狗 6000 拍。
- 漏电模式每次测量只插入**一笔**巡检（题面约束）；测量结束后到达的请求标记为
  unserviced 而非排队到下一笔测量。电压通道确定性数据由仿真模型生成
  （`0x500+13*k`），电流四笔原码来自 API 入参。
- 读端停顿建模为“每次 valid 就绪后等待 N 拍再给一个周期 ready”的确定性反压；
  未建模随机/多拍 ready 波形，但轨迹与公平性核对基于实际握手，任何 ready 模式
  下 RTL 的保持与串行化语义都成立（非对称场景与长停顿矩阵已覆盖）。
- 构建沙箱本身没有 Docker 守护进程，故未在本机执行 `docker compose up`；
  已用独立 Compose 二进制通过 `docker compose config` 校验，并在同一 Debian 12 /
  Python 3.11 环境中用与 Dockerfile 相同的包版本完成全部仿真、综合与 HTTP 实测。
  镜像内可运行两套验证：
  `docker compose run --rm adc-bench-api python3 scripts/verify_scenarios.py` 与
  `docker compose run --rm adc-bench-api python3 scripts/verify_leak_scenarios.py`。
  详见 [`DELIVERY.md`](DELIVERY.md)。
