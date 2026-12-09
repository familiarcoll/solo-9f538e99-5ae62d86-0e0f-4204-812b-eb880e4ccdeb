"""Pydantic models for the ADC sample-run API."""

from __future__ import annotations

from pydantic import BaseModel, Field


class SampleRunRequest(BaseModel):
    """Parameters for the in-repository two-channel sample.

    Both channels (ch0 = voltage, ch1 = current) request two samples each.
    The parameters are passed to the Icarus Verilog testbench as plusargs and
    change only timing (ADC response latency / reader back-pressure), not the
    request pattern or the scheduling/discard rules.
    """

    adc_delay: int = Field(
        default=4, ge=0, le=200,
        description="ADC 回报延时（时钟拍）。ADC 模型从收到启动 strobe 到返回 "
                    "adc_valid 的延迟参数；越大转换越慢。实际 start→done 拍数见 "
                    "conversions[].latency_cycles。",
        json_schema_extra={"examples": [0, 4, 20, 50]},
    )
    reader_stall: int = Field(
        default=2, ge=0, le=200,
        description="读端停顿（时钟拍）。每次有效读数就绪后，读端等待该拍数再拉高 "
                    "rd_ready 完成握手；模拟读端反压。0 表示就绪后下一拍即握手。",
        json_schema_extra={"examples": [0, 2, 10, 50]},
    )


class HealthResponse(BaseModel):
    status: str
    iverilog: str
    vvp: str
    repo_root: str
    sample_files: list[str]
