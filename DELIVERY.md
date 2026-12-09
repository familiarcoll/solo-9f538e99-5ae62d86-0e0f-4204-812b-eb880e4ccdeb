# 交付说明（DELIVERY）

任务：电池测试台双路 12 位 ADC 采样控制器（可综合 Verilog + FastAPI `/docs`
可调参数跑随仓 Icarus 样例 + Docker Compose 启动 + Yosys 锁存器检查 +
交付前关键场景核对）。

日期：2026-12-08。工作目录 `/workspace`（git 仓库初始为空归档提交
`fb15b0e`，本次全部为新增文件，未提交 git——按约定等待明确的提交指示）。

---

# 增补：漏电测量模式（2026-12-09）

在**不改动**已交付 `adc_sample_ctrl.v` 与原 `/api/run` 的前提下，新增独立的
漏电测量模式：一笔测量采集**四个有效电流（ch1）原码并给出精确平均值**，
支持测量中插入**单笔电压巡检**，原接口与容器化方式保持可用。

## A. 新增 RTL：`rtl/leak_measure_ctrl.v`

- 单时钟/同步高有效复位，单 `always @(posedge clk)` 时序块，所有寄存器在
  复位分支与每个 FSM 分支均有赋值；Yosys 综合 **0 锁存器**、check 0 problems
  （`reports/leak_yosys_synth.log`，322 cells，仅 `$_SDFF*` 边沿触发器）。
- FSM：`S_IDLE → S_C_DISC（电流弃样）→ S_C_REAL（电流有效）⇄ S_V_REAL
  （巡检电压有效）`。
- **ADC 转换不重叠**：每次 `adc_start` 都在上一笔 `adc_valid` 之后发出；
  TB 与解析器双重核对 start_cycle 严格晚于上一笔 done_cycle。
- **弃样**：测量的首次选通（电流）必弃；巡检回到电流后的首个电流转换因
  换路必弃。电压通道在一次测量中只被选通一次、只做一笔有效转换，故无
  「第二次选通电压」需要弃样。弃样数实测为 1（无巡检/末段插入）或 2
  （巡检后回切），由 `discard_count` 与逐笔 `discarded` 字段标出。
- **精确平均**：14 位累加器 `sum_reg`（4×4095=16380 不溢出），输出
  `avg_quotient = sum>>2`、`avg_remainder = sum[1:0]`，即精确值
  `商 + 余数/4`。
- **巡检语义**：`vreq` 单拍脉冲可在测量中任意拍到达，在当前转换边界被
  锁存（`vreq_ack` 脉冲、`vreq_pending` 观测），不中止在途转换；已累积的
  电流样本全部保留并计入平均。每笔测量最多一次巡检（`patrol_seen` 粘滞，
  后续脉冲忽略）；空闲时的脉冲忽略。第 4 个电流转换期间到达的巡检仍先
  服务（`finish_after_volt`），电压有效后直接结束，不多跑第 5 次电流转换。

## B. 新增仿真：`sim/leak_adc_model.v`、`sim/tb_leak.v`

- ADC 模型本地镜像 DUT 弃样判定；电流有效转换按 `+i0..+i3` 顺序返回四个
  API 原码（弃样不消耗原码），电压有效转换返回确定性 `0x500+13*k`。
- TB plusarg：`+adc_delay=`（0..4）、`+vreq_cycle=`（相对测量开始的巡检
  请求拍，1 起算；0=不巡检）、`+i0..+i3=`。输出 `@@L*` 行协议：逐拍
  `@@LCYC`、转换 `@@LCSTART/@@LCDONE`（含 `disc` 弃样标注）、电流样本
  `@@LCSAMP`、巡检 `@@LVREQ/@@LVREQACK/@@LVDONE`、自检 `@@LCHECK`、
  `@@LEND`；含 6000 拍看门狗。
- 解析器 `app/leak_traceparse.py` 产出均值（商/余数/精确值串）、电压原码、
  逐拍轨迹、转换与握手记录、弃样标注，并独立复核精确平均、转换不重叠、
  巡检 ≤26 拍预算。

## C. 新增 API（原 `/api/run` 完全不变）

- `POST /api/leak/run`（别名 `POST /leak/run`），请求体
  `LeakMeasureRequest{current_codes[4]（0..4095）, adc_delay（0..4，默认4）,
  patrol_request_cycle（1..200，可空）}`；Pydantic 越界/个数不符返回 422。
- `GET /api/leak/run?i0&i1&i2&i3&adc_delay&patrol_request_cycle` 便捷方式。
- 响应含 `result.average{quotient,remainder,exact_value,average_x4}`、
  `result.voltage_raw`、`patrol{request_cycle,latch_cycle,valid_cycle,
  latency_request_to_valid_cycles,budget_cycles=26,within_budget,note}`、
  `conversions[]`（逐笔 `discarded`）、`current_samples[]`、`handshakes{}`、
  `cycle_trace[]`、`summary.checks[]`。巡检晚于测量结束时 HTTP 仍 200，
  `ok=false` 且 `patrol.note` 明确标注 unserviced（不是工具失败）。
- runner `app/leak_sim_runner.py` 复用原工具解析，并在本地沙箱优先使用
  FHS 重定位前缀 `.tools/ivlroot`（见下条）；Docker 内系统 iverilog 直接命中。

## D. 本地工具链重定位（仅沙箱，不进镜像/不入库）

解压的 Debian iverilog 把模块目录硬编码为 `/usr/lib/x86_64-linux-gnu/ivl`
且按 `/proc/self/exe` 推导相对路径，沙箱无 root 无法建系统符号链接。
解决：在 `.tools/ivlroot/usr/{bin,x86_64-linux-gnu}` 下重建 FHS 布局
（复制 iverilog/vvp，`ivl` 目录软链到 `.tools/eda` 实体），runner 与
`serve_local.sh`/`Makefile`/`run_sample.sh` 让该前缀优先于 PATH。
Docker 镜像走 apt 安装的 `/usr/bin/iverilog`，不受影响。

## E. 实测结果（本沙箱真实执行，`scripts/verify_leak_scenarios.py`）

- 扫描 adc_delay **0..4** × 巡检请求拍 **1..60**，共 105 个服务窗口点 +
  无巡检/边界/20 组随机码/迟到巡检/Yosys，合计 **1031 项断言全部 PASS**。
- **巡检请求提出 → 有效电压转换值最坏延迟**：

  | adc_delay | 最坏延迟（拍） | 出现于请求拍 | 预算 26 |
  |---:|---:|---:|:---:|
  | 0 | 14 | 1 | PASS |
  | 1 | 14 | 1 | PASS |
  | 2 | 17 | 1 | PASS |
  | 3 | 20 | 1 | PASS |
  | 4 | **23** | 1 | PASS |

  全局最坏 **23 拍 ≤ 26**，留 3 拍余量。
- 所有场景四笔电流原码顺序恒定、`sum_raw` 恒定、精确平均正确（含
  全 0、全 4095、余数 1/2/3 情形）；转换零重叠；迟到巡检正确标注
  unserviced 且不产生电压转换。
- 产物：`reports/leak_scenario_results.json`、
  `reports/leak_verification_report.md`、`reports/leak_sample_response.json`、
  `reports/leak_measure_ctrl_synth.v`、`reports/leak_yosys_synth.log`。
- 复现：`make verify-leak`、`make sim-leak VC=12`、
  `POST /api/leak/run`；原 `make verify` / `/api/run` 回归仍全 PASS。

---


## 1. 做了什么

### 1.1 可综合 RTL：`rtl/adc_sample_ctrl.v`

- 单时钟 `clk`、同步高有效复位 `rst`；仅用 Verilog-2001 风格时序/组合逻辑，
  无 `initial`、无 `#delay`、无锁存器推断风险写法。
- 两路独立 ready/valid 请求口 `req_valid[1:0] / req_ready[1:0]`
  （bit0=电压 ch0，bit1=电流 ch1），每路计数队列深度 `Q_DEPTH=4`
  （`acc` 受理计数 / `srv` 调度计数 / `pending=acc-srv`）。
- 共享读输出口 `rd_data[11:0] / rd_ch / rd_valid / rd_ready`：
  正式转换结果就绪当拍锁存，`rd_valid` 与数据、通道保持到 `rd_ready` 握手。
- ADC 侧 `adc_start` 单拍 strobe + `adc_ch` 通道 + 延迟回报
  `adc_data/adc_valid`；FSM 为
  `IDLE → WAIT_DISC → WAIT_CONV → OUT → IDLE`。
- 弃样规则严格按题意：`need_discard = !ever_started || (pick_ch != last_start_ch)`，
  即复位后首次选通弃首笔、每次换路弃新通道首笔；弃笔转换完成后对**同通道**
  自动补发正式转换。`discard_count` 硬件计数。
- 调度为严格 round-robin（交付握手后指针翻到另一路，IDLE 优先选指针通道），
  保证一路等待下一笔期间另一路交付数有界；规范样例最紧区间实测恰好为上限 2。
- 观测口 `discard_count / deliver_count / fsm_state` 供 TB 与核对使用。

### 1.2 仿真与随仓样例：`sim/`

- `adc_model.v`：12 位 ADC 行为模型，单转换串行，延时由 `+adc_delay=`
  plusarg（或参数 `DELAY`）配置，输出确定性 12 位数据（按通道/转换序号），
  便于数据完整性核对。
- `tb_sample.v`：**随仓样例**。复位后两路并行、各连续请求 **2 笔**
  （valid 保持到 2 次握手，背靠背无气泡）；读端按 `+reader_stall=`
  对每次交付做确定性反压。输出 `@@CYC` 逐拍行 + `@@ACK/CSTART/CDONE/
  DELIVER/CHECK/END` 事件协议；含 4 项 TB 自检与 2000 拍看门狗。
- `tb_asym.v`：关键场景二，ch0 背靠背 4 笔，ch1 等 ch0 首笔交付后再请求 2 笔，
  用于压测换路弃样计数与公平性偏斜场景。
- `run_sample.sh`：命令行一键编译运行样例（自动在 PATH 与 `.tools/eda`
  本地前缀中找工具）。

### 1.3 FastAPI 服务：`app/`

- `main.py`：`FastAPI` 应用，`/docs`（Swagger UI，请求体模型即两个参数，
  带中文 description、默认值与 0..200 范围）、`/` 中文表单页、
  `POST /api/run`（主接口）、`GET /api/run`（浏览器/curl 便捷方式）、
  `/api/health`、`/api/tools`。
- `models.py`：`SampleRunRequest{adc_delay=4, reader_stall=2}`，Pydantic
  范围校验，越界返回 422（已实测 `adc_delay=999 → 422`）。
- `sim_runner.py`：定位 `iverilog/vvp`（环境变量 → PATH → `.tools/eda`
  回退），每次请求用 `-g2012 -Wall` 编译三份源到独立临时目录并运行 vvp
  传 plusarg，捕获版本/警告/耗时，结束清理临时目录；编译/超时/工具错误
  分别映射为 500/504。
- `traceparse.py`：解析轨迹并计算——逐拍结构化行、请求/交付握手清单、
  转换记录（起止拍/延迟/弃样/数据）、**各路首笔请求提出→交付拍数**、
  总弃样数、逐请求公平性配对核对（区间内另一路交付数 ≤2）、
  交付数据与 ADC 转换数据一致性、TB 自检汇总。

### 1.4 容器化：`Dockerfile` + `docker-compose.yml`

- 镜像 `python:3.11-slim-bookworm`，apt 安装 `iverilog`、`yosys`、
  `berkeley-abc`、`curl`；pip 安装锁定版本 `requirements.txt`
  （fastapi 0.115.6 / uvicorn[standard] 0.34.0 / pydantic 2.10.4，
  与本机实测一致）；拷贝 `app/ rtl/ sim/ yosys/ scripts/ reports/`；
  暴露 8000，带 `/api/health` HEALTHCHECK；CMD 启动 uvicorn。
- Compose 服务 `adc-bench-api` 映射 `8000:8000`，注入
  `IVERILOG_BIN/VVP_BIN=/usr/bin/...`，`restart: unless-stopped`。
  可用 `docker compose run --rm adc-bench-api python3 scripts/verify_scenarios.py`
  在同镜像内跑全套验证。
- `.dockerignore` 排除 `.tools/`、`.git/`、`build/`、缓存等。

### 1.5 Yosys 锁存器检查：`yosys/synth_check.ys` + `scripts/`

- 脚本执行 `read_verilog → hierarchy -top → synth（含 ABC）→ check →
  write_verilog → stat`，产物 `reports/yosys_synth.log`、
  `reports/adc_sample_ctrl_synth.v`。
- `check_latches.py` 从最终 stat 块统计 `$latch/$_DLATCH_*` 单元并扫描
  “latch inferred” 警告，任一出现即退出 1；另统计边沿触发器。
- **负对照已验证**：故意写的 `always @(*) if(en) q=d;` 组合不完整赋值
  被检查器正确判为 `$_DLATCH_P_ ×1` 并 FAIL（退出码 1），证明检查有效。

### 1.6 关键场景核对：`scripts/verify_scenarios.py`

同一套 runner/parser 跑：7 组 `(adc_delay, reader_stall)` 矩阵
（默认 4/2、0/0、1/0、3/1、10/5、50/20、100/100）+ 非对称 tb_asym +
Yosys 检查；全部断言通过才退出 0；产出
`reports/scenario_results.json`、`reports/verification_report.md`、
`reports/sample_default_response.json`（默认参数完整 API 响应）、
`reports/asym_result.json`。

---

## 2. 实测结果（均在本沙箱真实执行）

工具链（用户本地前缀，Debian bookworm 官方包解压运行，与 Dockerfile 同源版本）：

- `Icarus Verilog version 11.0 (stable)`：编译 `rtl+sim` 零错误
  （仅 RTL 无 timescale 的提示性 warning，RTL 本身不需要 timescale）。
- `Yosys 0.23 (git 7ce5011c24b)` + `berkeley-abc 1.01+20221019...`：
  综合退出码 0，`check` → **Found and reported 0 problems**。
- Python 3.11.2 + FastAPI 0.115.6 / Uvicorn 0.34.0 / Pydantic 2.10.4。

### 2.1 随仓样例默认参数（delay=4, stall=2）

TB 四项自检全部 `pass=1`，`@@END result=OK cyc=79`：

| 指标 | 实测值 |
|---|---|
| 请求受理 | ch0=2（拍 6、7），ch1=2（拍 6、7） |
| 交付 | ch0=2（拍 23 数据 4D2、拍 57 数据 516）；ch1=2（拍 40 数据 9D4、拍 74 数据 A48） |
| 转换记录 | 共 8 笔：弃样 4（seq 1/3/5/7）+ 正式 4（seq 2/4/6/8），数据逐笔与交付一致 |
| **总弃样数** | **4**（复位后首次选通 ch0 1 笔；ch0→ch1、ch1→ch0、ch0→ch1 三次换路各 1 笔） |
| **ch0 首笔提出→交付** | 提出拍 6 → 交付拍 23 = **17 拍** |
| **ch1 首笔提出→交付** | 提出拍 6 → 交付拍 40 = **34 拍** |
| 公平性 | 4 个请求配对区间内另一路交付数依次为 0/1/1/**2**，上限 2，`pass=true`，`max=2` |
| 输出保持 | c20 起 `rd_valid=1` 且 `rd_data=4D2/rd_ch=0` 连续保持到 c23 握手，无变化（脚本核对 0 违例） |

HTTP 实测（服务经 `scripts/serve_local.sh` 在 `0.0.0.0:8000` 运行）：

- `GET /api/health` → 200，返回 iverilog/vvp 版本与源文件清单。
- `GET /docs` → 200，页面含 Swagger UI；`/openapi.json` 中
  `POST /api/run` 请求体含 `adc_delay`（default 4, 0..200, 中文说明）与
  `reader_stall`（default 2, 0..200）。
- `POST /api/run {"adc_delay":6,"reader_stall":3}` → **HTTP 200**，
  49 KB JSON，`ok=true`，99 拍、弃样 4、首笔延迟 ch0=22/ch1=44、
  公平 max=2、8 条转换、99 行逐拍轨迹；端到端耗时约 0.03 s
  （含重新编译）。响应已存 `reports/api_run_example.json`。
- `POST` 越界 `adc_delay=999` → **HTTP 422**（Pydantic 校验）。
- `GET /api/run?adc_delay=2&reader_stall=1` → 200，59 拍、弃样 4，
  与命令行 `sim/run_sample.sh 2 1` 输出 `@@END ... cyc=59` 一致。

### 2.2 参数矩阵（`reports/verification_report.md` 摘要）

| 场景 | delay/stall | 总拍 | 弃样 | ch0/ch1 首笔延迟 | 公平 max |
|---|---|---:|---:|---|---:|
| default | 4/2 | 79 | 4 | 17 / 34 | 2 |
| fast_zero | 0/0 | 47 | 4 | 9 / 18 | 2 |
| delay1_stall0 | 1/0 | 47 | 4 | 9 / 18 | 2 |
| small | 3/1 | 67 | 4 | 14 / 28 | 2 |
| medium | 10/5 | 139 | 4 | 32 / 64 | 2 |
| long | 50/20 | 519 | 4 | 127 / 254 | 2 |
| very_long | 100/100 | 1239 | 4 | 307 / 614 | 2 |

7 组全部断言通过（`verify_scenarios.py` 退出码 0）：计数/弃样/交付恒正确，
所有 TB+Python 检查通过，延迟随参数单调增长，最长组合仍在看门狗内。

### 2.3 非对称场景 `tb_asym`

ch0 受理 4 笔（拍 6..9），ch1 在 ch0 首笔交付（拍 23）后受理 2 笔
（拍 24、25）。实测交付顺序 ch0@23、ch0@34、ch1@51、ch0@68、ch1@85、
ch0@102；弃样 **5**（首次选通 1 + 四次换路；ch0 连续同路的第 2 笔
disc=0 不弃），TB 四项自检通过；公平性逐请求区间最大他路交付=2
（ch1 第 2 笔区间内 ch0 交付 2 笔），数据完整性核对通过。

### 2.4 Yosys 锁存器检查

`scripts/synth_check.sh` 退出码 0，检查器输出
`[PASS] no $latch / $_DLATCH_* cells in stat output`、
`[PASS] no 'latch inferred' warnings (2 'No latch inferred' notes)`、
`RESULT: PASS`。最终 stat：378 cells = 纯组合门
（`$_AND_/$_OR_/$_XOR_/$_MUX_/...`）+ `$_SDFFE_PP0P_ ×84` +
`$_SDFF_PP0_ ×1`（全部为边沿触发器，带同步复位/使能），**锁存器 0**。

### 2.5 Docker Compose 配置校验

沙箱内无 Docker 守护进程/CLI（容器环境未挂载 docker.sock、无 root），
无法实际 `docker compose up`。已下载官方 Compose v5.8.1 静态二进制执行
`docker-compose -f docker-compose.yml config`：**退出码 0**，
正确解析 build context、端口 `8000:8000`、healthcheck、环境变量。
Dockerfile 所用 apt 包（iverilog 11.0-1.1+b1、yosys 0.23-6、
berkeley-abc 1.01+…-4）正是本沙箱下载解压并成功运行的同一 bookworm
版本；requirements 版本即本机实际安装并跑通 HTTP 服务的版本。

---

## 3. 复现实验

```bash
# 方式 A：Docker（目标交付方式）
docker compose up --build
# 浏览器打开 http://localhost:8000/docs，填 adc_delay / reader_stall → Execute

# 方式 B：本机已有 iverilog/yosys 与 Python 依赖
make verify        # 关键场景 + 综合检查（写 reports/）
make api           # 启动 http://localhost:8000/docs
bash sim/run_sample.sh 4 2

# 方式 C：本沙箱同款无 root 引导（工具已放在 .tools/，不入库）
bash scripts/serve_local.sh
python3 scripts/verify_scenarios.py
bash scripts/synth_check.sh
```

关键产物：`reports/verification_report.md`（矩阵表）、
`reports/scenario_results.json`（机器可读）、
`reports/sample_default_response.json`（API 完整响应样例）、
`reports/yosys_synth.log` 与 `reports/adc_sample_ctrl_synth.v`。

---

## 4. 待补项 / 已知限制（如实记录）

1. **未在本沙箱真正执行 `docker compose up`**：环境无 Docker 守护进程且
   非 root、无 socket；已用 `compose config` 校验编排，并以同版本工具链/
   依赖在宿主机直接跑通全部仿真、综合与 HTTP。在具备 Docker 的环境中
   应执行一次 `docker compose up --build` 做最终镜像级确认（建议补一条
   CI 任务构建镜像并 `curl /api/health` + 一次 `/api/run`）。
2. **Swagger UI 静态资源走 CDN**（FastAPI 默认 `cdn.jsdelivr.net`）：
   `/docs` 页面与 OpenAPI 已实测 200 且参数 schema 正确；若 grading 浏览器
   完全离线，需把 `swagger-ui-dist` 资源 vendoring 到 `app/static/` 并
   自定义 `/docs`（当前未做，API 本身与网络无关）。
3. **读端停顿模型为确定性逐笔 N 拍**，未实现随机 ready/多周期波形；
   但 RTL 的保持/反压语义与轨迹核对基于实际握手，矩阵最长 stall=100 与
   非对称场景已覆盖长反压。如需更贴近真实，可在 TB 增加 LFSR 随机
   `rd_ready` 模式并复用 `traceparse` 核对。
4. 尚未添加 pytest 形式的自动化测试目录与 VCD/波形导出；
   `scripts/verify_scenarios.py` 已是可重复的断言式场景套件（退出码语义
   可直接接 CI），后续可包装为 pytest 并加 `--vcd` 转储。
5. 未做时序/面积评估（未指定工艺库）；Yosys 仅做通用综合与锁存器检查，
   若要上 FPGA/ASIC 可再接 `synth_ice40`/`synth_xilinx` 或目标工艺
   `dfflibmap`/ABC 时序报告。
6. 代码与报告目前均为工作区未提交状态（任务未要求 git 提交）；需要时可按
   仓库约定创建提交（提交信息将附 Co-Authored-By 行）。

---

## 5. 需求对照自检

| 需求 | 状态 | 证据 |
|---|---|---|
| 可综合 Verilog 采样控制器，单时钟、同步复位 | 完成 | `rtl/adc_sample_ctrl.v`；Yosys 综合通过 |
| 两路 ready/valid 请求，ADC 单笔、回报可延迟 | 完成 | 独立 `req_valid/ready[1:0]`；ADC 模型延时 plusarg |
| 复位后首次选通 + 每次换路丢弃首笔 | 完成 | 默认样例弃 4；非对称弃 5 与换路序列逐一吻合 |
| 每个受理请求恰好交付一笔 | 完成 | 受理=交付=2/2（非对称 4/2）；`acc==srv`；数据配对一致 |
| valid/读数/通道就绪即拉高并保持到握手 | 完成 | 轨迹 c20..c23 保持 0 违例；握手周期与事件一致 |
| 一路请求到下一笔交付期间另一路最多交付 2 | 完成 | 解析器逐请求核对，最大=2，`fairness.pass=true` |
| `/docs` 设置两个延时参数并提交运行随仓样例 | 完成 | Swagger + OpenAPI schema；POST 实测 200/422 |
| 返回逐拍握手、转换记录、首笔拍数、总弃样 | 完成 | 响应字段与 `reports/sample_default_response.json` |
| Docker Compose 启动服务 | 完成（文件+config 校验；本机无 daemon 未实跑） | `Dockerfile`/`docker-compose.yml`；`compose config` rc=0 |
| Yosys 检查意外锁存器 | 完成 | 0 latch 单元；负对照可检出 |
| 交付前跑关键场景并核对、写清结果与待补 | 完成 | `scripts/verify_scenarios.py` 全 PASS；本文件 + `reports/` |
