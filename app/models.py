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


class LeakMeasureRequest(BaseModel):
    """Leakage measurement mode: exact average of four current raw codes.

    One simulation runs one measurement over the single shared ADC.  An
    optional single voltage patrol request can be inserted at a fixed
    measurement-relative cycle; current samples already accumulated remain
    part of the average when the patrol is serviced.
    """

    current_codes: list[int] = Field(
        min_length=4, max_length=4,
        description="四个 12 位电流原码（ADC ch1 有效转换的原始读数，0..4095），"
                    "按测量中采集顺序给出，控制器对这四笔有效原码求精确平均值。",
        json_schema_extra={"examples": [[100, 200, 300, 400],
                                        [0, 1, 4094, 4095],
                                        [1024, 1024, 1024, 1024]]},
    )
    adc_delay: int = Field(
        default=4, ge=0, le=4,
        description="ADC 回报延时（时钟拍），规范范围 0..4。在此范围内，从电压巡检"
                    "请求提出到取得有效电压转换值最多 26 拍（逐拍仿真实测核对）。",
        json_schema_extra={"examples": [0, 1, 2, 3, 4]},
    )
    patrol_request_cycle: int | None = Field(
        default=None, ge=1, le=200,
        description="电压巡检请求拍（相对测量开始，cycle 1 = 启动沿）。每次测量最多"
                    "插入一笔巡检；null/省略表示不插入。晚于测量结束的请求不会被受理，"
                    "响应中会明确标注。",
        json_schema_extra={"examples": [None, 1, 6, 12, 24, 30]},
    )


class HealthResponse(BaseModel):
    status: str
    iverilog: str
    vvp: str
    repo_root: str
    sample_files: list[str]
