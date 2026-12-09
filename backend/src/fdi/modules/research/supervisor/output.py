"""The supervisor's structured model output (the `understand` node's
`Understanding`) and the small readers of model output its nodes share. Cut out of
the graph module when Task 17 split it; bodies verbatim."""

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from fdi.modules.agents.domain.plan import (
    Intent,
)
from fdi.modules.agents.domain.responses import fence_report_data, tool_message_content
from fdi.modules.companies.domain.issuer import fiscal_year_period
from fdi.modules.research.domain.report import ReportKind

# --------------------------------------------------------------------------
# Structured model output
# --------------------------------------------------------------------------


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Understanding(_Lenient):
    intent: Intent = Intent.LOOKUP
    company_names: list[str] = Field(default_factory=list)
    fiscal_years: list[str] = Field(default_factory=list)
    basis: Literal["consolidated", "standalone"] | None = None
    clarification: str | None = None
    reason: str = ""


def _fiscal_years(values: Sequence[object]) -> list[str]:
    out: list[str] = []
    for v in values:
        if isinstance(v, str):
            period = fiscal_year_period(v.replace("FY", "").strip()) or fiscal_year_period(v)
            label = period[0] if period else (v if re.fullmatch(r"FY\d{4}", v) else None)
            if label and label not in out:
                out.append(label)
    return out[:10]


def _data_tool_message(result: object) -> str:
    """A tool result as the model sees it: bounded, inside a data block."""
    return fence_report_data(tool_message_content(result))


def _report_kind(value: object) -> ReportKind:
    try:
        return ReportKind(str(value))
    except ValueError:
        return ReportKind.FINANCIAL_ANALYSIS
