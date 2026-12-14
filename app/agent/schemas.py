"""Planning ↔ 실행 노드 ↔ Tool 사이의 공통 계약.

Intent, 사용자 조건, What-if 구분 등 Structured Output 스키마는 Agent 구현 시 추가합니다.
"""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from app.tools.base import Domain


class Task(BaseModel):
    """Plan을 구성하는 단일 Tool 호출 단위."""

    id: str = Field(description="Plan 내 고유 ID (예: t1)")
    domain: Domain
    tool_name: str = Field(description="Tool Registry에 등록된 Tool 이름")
    args: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list, description="선행 Task ID 목록")


class Plan(BaseModel):
    tasks: list[Task] = Field(default_factory=list)


class TaskStatus(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"  # 선행 Task 실패 등으로 실행하지 않음


class TaskResult(BaseModel):
    task_id: str
    status: TaskStatus
    data: Any = None
    error: str | None = None
