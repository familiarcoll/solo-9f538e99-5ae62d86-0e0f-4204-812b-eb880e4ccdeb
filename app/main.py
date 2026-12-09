"""FastAPI service: configure ADC delay / reader stall in /docs and run the
in-repository Icarus Verilog two-channel sample.

Run locally (dev toolchain under .tools):
    PYTHONPATH=.tools/pylibs python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000

Or with Docker Compose:
    docker compose up --build
Then open http://localhost:8000/docs .
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse

from .models import HealthResponse, SampleRunRequest
from .sim_runner import (
    REPO_ROOT,
    SOURCE_FILES,
    SimCompileError,
    SimTimeoutError,
    SimToolError,
    find_tool,
    run_sample,
    tool_version,
)

app = FastAPI(
    title="电池测试台 · 双路 12 位 ADC 采样控制器仿真服务",
    version="1.0.0",
    description=(
        "用可综合 Verilog 实现单时钟、同步复位的双路 ADC 采样控制器。"
        "在 /docs 的 **POST /api/run** 中设置 `adc_delay`（ADC 回报延时）和 "
        "`reader_stall`（读端停顿），提交后服务端用 Icarus Verilog 编译并运行"
        "随仓样例 `sim/tb_sample.v`（两路各连续请求两笔），返回：\n\n"
        "- `cycle_trace`：逐拍信号与握手；\n"
        "- `handshakes`：请求/交付握手清单；\n"
        "- `conversions`：每笔转换记录（通道、起止拍、是否弃样、数据）；\n"
        "- `summary.first_request_latency`：各路首笔请求提出→交付拍数；\n"
        "- `summary.discarded_total`：总弃样数（复位后首次选通 + 每次换路首笔）；\n"
        "- `summary.fairness`：『一路等待下一笔期间另一路最多交付两笔』的逐请求核对。"
    ),
)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index() -> str:
    return """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>ADC 采样控制器仿真服务</title>
<style>body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;max-width:860px;
margin:48px auto;padding:0 24px;line-height:1.6;color:#1f2937}
code{background:#f3f4f6;padding:2px 6px;border-radius:4px}
a{color:#2563eb} .card{border:1px solid #e5e7eb;border-radius:10px;padding:20px 24px;margin:16px 0}
button{background:#2563eb;color:#fff;border:0;border-radius:8px;padding:10px 18px;font-size:15px;cursor:pointer}
input{padding:8px;border:1px solid #d1d5db;border-radius:6px;width:90px}
pre{background:#0f172a;color:#e2e8f0;padding:14px;border-radius:8px;overflow:auto}</style></head>
<body>
<h1>电池测试台 · 双路 12 位 ADC 采样控制器</h1>
<p>单时钟 / 同步复位 / 两路 ready-valid 请求 / 单 ADC 转换可延迟回报 /
首次选通与换路弃首笔 / 每受理请求恰好一笔有效读数 / 另一路在等待期最多交付两笔。</p>
<div class="card">
<h2>接口文档（可直接提交参数）</h2>
<p>打开 <a href="/docs">/docs (Swagger UI)</a>，执行 <code>POST /api/run</code>。</p>
</div>
<div class="card">
<h2>快速试跑（本页表单）</h2>
<label>ADC 回报延时 adc_delay = <input id="d" type="number" value="4" min="0" max="200"></label><br><br>
<label>读端停顿 reader_stall = <input id="s" type="number" value="2" min="0" max="200"></label><br><br>
<button onclick="run()">提交运行</button>
<pre id="out">等待提交…</pre>
</div>
<div class="card"><h2>命令行</h2>
<pre>curl -s -X POST http://localhost:8000/api/run -H 'Content-Type: application/json' \\
  -d '{"adc_delay": 6, "reader_stall": 3}' | python3 -m json.tool | less</pre>
<p>健康检查：<a href="/api/health">/api/health</a> ｜ OpenAPI：<a href="/openapi.json">/openapi.json</a></p>
</div>
<script>
async function run(){
  const d=parseInt(document.getElementById('d').value||'0',10);
  const s=parseInt(document.getElementById('s').value||'0',10);
  const out=document.getElementById('out'); out.textContent='运行中（编译+仿真）…';
  try{
    const r=await fetch('/api/run',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({adc_delay:d,reader_stall:s})});
    const j=await r.json();
    if(!r.ok){out.textContent='ERROR '+JSON.stringify(j,null,2);return;}
    const sm=j.summary;
    out.textContent=JSON.stringify({ok:j.ok,params:j.params,
      cycles:sm.cycles_total,discarded:sm.discarded_total,
      first_latency:sm.first_request_latency,fairness:sm.fairness.max_other_deliveries,
      checks:sm.checks},null,2);
  }catch(e){out.textContent='请求失败: '+e;}
}
</script>
</body></html>"""


@app.get("/api/health", response_model=HealthResponse, tags=["meta"])
def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        iverilog=tool_version("iverilog", ["-V"]),
        vvp=tool_version("vvp", ["-V"]),
        repo_root=str(REPO_ROOT),
        sample_files=[str(p.relative_to(REPO_ROOT)) for p in SOURCE_FILES],
    )


@app.post("/api/run", tags=["simulation"])
@app.post("/run", tags=["simulation"])
def run_sample_api(req: SampleRunRequest) -> JSONResponse:
    """Run the repository sample with the requested timing parameters.

    Registered at both /api/run (canonical) and /run (short alias).
    """
    try:
        result = run_sample(req.adc_delay, req.reader_stall)
    except SimCompileError as exc:
        raise HTTPException(status_code=500, detail={
            "stage": "compile", "command": exc.cmd, "stderr": exc.stderr,
            "hint": "检查 Icarus Verilog 是否安装（Docker 镜像内已含 iverilog）。",
        }) from exc
    except SimTimeoutError as exc:
        raise HTTPException(status_code=504, detail={"stage": "simulation", "message": str(exc)}) from exc
    except SimToolError as exc:
        raise HTTPException(status_code=500, detail={"stage": "tool", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001 - surface any runner failure to /docs
        raise HTTPException(status_code=500, detail={"message": f"{type(exc).__name__}: {exc}"}) from exc

    status = 200 if result.get("ok") else 422
    return JSONResponse(status_code=status, content=result)


@app.get("/api/run", tags=["simulation"])
@app.get("/run", tags=["simulation"])
def run_sample_get(adc_delay: int = 4, reader_stall: int = 2) -> JSONResponse:
    """GET convenience wrapper so the sample can be triggered from a browser/curl."""
    if not (0 <= adc_delay <= 200 and 0 <= reader_stall <= 200):
        raise HTTPException(status_code=422, detail="parameters must be within [0, 200]")
    return run_sample_api(SampleRunRequest(adc_delay=adc_delay, reader_stall=reader_stall))


# Expose tool resolution for operational checks.
@app.get("/api/tools", tags=["meta"])
def tools() -> dict[str, str]:
    return {"iverilog": find_tool("iverilog"), "vvp": find_tool("vvp")}
