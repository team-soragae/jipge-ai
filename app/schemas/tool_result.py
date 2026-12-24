"""Tool 결과 공통 모델. (Part: 공통 / 리뷰: 소민)

기준: docs/tools/common-contract.md 4.1·4.2·6·6.1절.
도메인 Tool이 import해서 쓰므로 app/tools가 아니라 app/schemas에 둔다
(의존 방향 tools → domains → core).
"""

from datetime import date
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, JsonValue

# ----------------------------------------------------------------------------
# enum (4.1절, 4.2절)
# ----------------------------------------------------------------------------


class ToolResultStatus(StrEnum):
    OK = "OK"
    NO_RESULT = "NO_RESULT"
    NEED_MORE_INFO = "NEED_MORE_INFO"


class WarningSeverity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"


# ----------------------------------------------------------------------------
# 공통 모델 최소 스키마 (6.1절)
# ----------------------------------------------------------------------------


class _StrictModel(BaseModel):
    """6.1절: 임의 필드 추가를 금지한다."""

    model_config = ConfigDict(extra="forbid")


class MissingField(_StrictModel):
    path: str
    reason_code: str
    required_by: list[str] = []


class ToolWarning(_StrictModel):
    code: str
    severity: WarningSeverity
    message_key: str
    safe_message: str


class Assumption(_StrictModel):
    path: str
    value: JsonValue
    reason_code: str


class SourceRef(_StrictModel):
    source_id: str | None = None
    title: str
    url: HttpUrl | None = None
    as_of_date: date | None = None
    page: int | None = Field(default=None, ge=1)
    article: str | None = None
    chunk_id: str | None = None


class ResultBasis(_StrictModel):
    evaluation_date: date
    sources: list[SourceRef] = []
    calculation_codes: list[str] = []


# ----------------------------------------------------------------------------
# ToolResult[T] (6절)
# ----------------------------------------------------------------------------


class ToolResult[T](_StrictModel):
    """8개 필드 모두 필수(6절 표). 목록과 버전 필드에도 기본값을 두지 않는다."""

    status: ToolResultStatus
    data: T | None
    missing_fields: list[MissingField]
    warnings: list[ToolWarning]
    assumptions: list[Assumption]
    basis: ResultBasis
    rule_version: str | None
    data_version: str | None
