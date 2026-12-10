from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Percent = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]
Rate = Annotated[float, Field(ge=0, le=1e13, allow_inf_nan=False)]


class Sample(BaseModel):
    cpu: Percent
    memory: Percent
    disk: Percent
    rx_bps: Rate = 0
    tx_bps: Rate = 0
    uptime: Annotated[int, Field(ge=0, le=10**10)] = 0
    hostname: Text
    platform: Text
    gpu_util: Percent | None = None
    gpu_mem: Percent | None = None
    power_w: Annotated[float, Field(ge=0, le=100000, allow_inf_nan=False)] | None = None
    temp_c: Annotated[float, Field(ge=-40, le=150, allow_inf_nan=False)] | None = None
    rtt_ms: Annotated[float, Field(ge=0, le=60000, allow_inf_nan=False)] | None = None
