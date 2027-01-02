"""턴 실행 기록(trace). (Part: 에이전트 / 담당: 소민)

무엇을 골랐고, 어떤 Tool을 불렀고, 어디서 실패했는지 남긴다(NFR-017·031, Refs #33).
완료·실패 보고에 넣어 Spring이 `turns.trace`에 저장한다. 서버 로그에는 남기지 않는다.

질문·답변 원문, 주소, 소득·자산 값은 넣지 않는다. 값은 VALUE_PATHS에 있는 조건만 남기고,
나머지는 경로만 남긴다. 새 조건이 생겨도 기본은 경로만이다.
"""

import hashlib
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from app.agent.intent import Intent, Scope, collect_slots
from app.agent.prompts import INTENT_PROMPT, INTENT_PROMPT_VERSION
from app.agent.tool_runner import ToolRun
from app.core.config import get_settings
from app.core.exceptions import JipgeError
from app.core.llm_log import LLMLog

logger = logging.getLogger(__name__)

TRACE_VERSION = 3  # 모양을 바꾸면 올린다. 3: searches에 찾은 문단 위치(hits)
PROMPT_HASH = hashlib.sha256(INTENT_PROMPT.encode()).hexdigest()[:8]
# 값까지 남기는 조건. 여기 없는 조건은 값을 남기지 않는다
VALUE_PATHS = {
    "commute.maxMinutes",
    "budget.depositMaxKrw",
    "budget.monthlyRentMaxKrw",
    "housing.rentTypes",
    "housing.buildingTypes",
    "housing.areaBands",
    "preferences",
    "region.sigunguCodes",
}


@dataclass
class TurnTrace:
    """턴을 실행하면서 채우고, 보고할 때 build()로 꺼낸다."""

    state: dict[str, Any]  # 접수 때 받은 state
    llm_log: LLMLog
    stage: str = "START"  # 지금 하는 일. 실패하면 failedStage가 된다
    intent: Intent | None = None  # 처음 뽑은 의도. 시작 카드 제출이면 None
    final_intent: Intent | None = None  # 앞 추천을 이어 가며 바뀐 뒤의 의도
    tools: list[dict[str, Any]] = field(default_factory=list)  # 부른 순서대로 담는다
    tool_started: float = 0.0  # Tool을 부르기 시작한 시각. 병렬 Tool은 함께 시작한다

    def start_tool(self, name: str) -> dict[str, Any]:
        """Tool을 부르기 전에 적는다. 도중에 멈춰도 어느 Tool이었는지 남는다.

        돌려준 기록을 finish_tool·fail_tool에 넘기면 병렬로 부른 Tool도 구분한다.
        """
        self.stage = "TOOL"
        self.tools.append({"name": name, "called": None, "status": "STARTED"})
        self.tool_started = time.monotonic()
        return self.tools[-1]

    def finish_tool(
        self, run: ToolRun, result_id: str | None, tool: dict[str, Any] | None = None
    ) -> None:
        """tool을 넘기지 않으면 마지막에 부른 Tool이다."""
        record = self.tools[-1] if tool is None else tool
        record |= {
            "called": run.called,
            "status": run.result["status"],
            "argPaths": sorted(name for name, v in run.saved_input.items() if v is not None),
            "missing": [item["path"] for item in run.result["missing_fields"]],
            "resultId": result_id,
            # 조건이 부족해 부르지 않았으면 Tool이 걸린 시간이 아니다
            "latencyMs": self._tool_ms() if run.called else None,
        }
        self.stage = "ANSWER"

    def fail_tool(self, error: Exception, tool: dict[str, Any] | None = None) -> None:
        """Tool이 실패했지만 안내하고 이어 간다. 턴은 성공할 수 있다."""
        record = self.tools[-1] if tool is None else tool
        record |= {
            "status": "ERROR",
            "errorCode": _error_name(error),
            "latencyMs": self._tool_ms(),
        }

    def _tool_ms(self) -> int:
        return round((time.monotonic() - self.tool_started) * 1000)

    def build(
        self, state_after: dict[str, Any] | None = None, error: BaseException | None = None
    ) -> dict[str, Any]:
        """Spring에 보낼 trace. 기록을 만들다 실패해도 답변은 나가야 하므로 예외를 올리지 않는다."""
        try:
            return self._build(state_after, error)
        except Exception as exc:
            logger.warning("trace를 만들지 못함: %s", type(exc).__name__)
            return {"v": TRACE_VERSION, "traceError": type(exc).__name__}

    def _build(
        self, state_after: dict[str, Any] | None, error: BaseException | None
    ) -> dict[str, Any]:
        settings = get_settings()
        final = self.final_intent
        for tool in self.tools:
            if tool["status"] == "STARTED":
                # 시간 초과나 오류로 도중에 멈췄다. 멈출 때까지 걸린 시간을 남긴다
                tool["latencyMs"] = self._tool_ms()
        return {
            "v": TRACE_VERSION,
            "testRound": settings.test_round,
            "appVersion": settings.app_version or None,
            "promptVersion": INTENT_PROMPT_VERSION,
            "promptHash": PROMPT_HASH,
            "llm": self._describe_llm(),
            "finalTask": final.task if final else None,
            **self._describe_conditions(state_after),
            "tools": self.tools,
            "failedStage": self.stage if error else None,
            "errorType": _error_name(error) if error else None,
            "llmCalls": self.llm_log.calls,  # 임베딩도 들어 있다. kind로 구분한다
            "searches": self.llm_log.searches,
        }

    def _describe_llm(self) -> dict[str, Any] | None:
        """처음 뽑은 의도와 조건. 값은 변환이 끝난 뒤의 값이다(평가 채점 기준과 같다)."""
        if self.intent is None:
            return None
        slots: list[dict[str, Any]] = []
        for scope in Scope:
            for path, value in collect_slots(self.intent.slots, scope).items():
                shown = {"value": value} if path in VALUE_PATHS else {"masked": True}
                slots.append({"scope": scope, "path": path, **shown})
        kept = {(slot["scope"], slot["path"]) for slot in slots}
        dropped = {(slot.scope, slot.path) for slot in self.intent.slots} - kept
        reason = self.llm_log.fallback_reason
        return {
            "source": "keyword" if reason else "llm",
            "fallbackReason": reason,
            "task": self.intent.task,
            "extraTasks": self.intent.extra_tasks,
            "slots": slots,
            "droppedPaths": sorted(f"{scope}.{path}" for scope, path in dropped),
        }

    def _describe_conditions(self, state_after: dict[str, Any] | None) -> dict[str, Any]:
        """저장한 조건. 실패한 턴은 조건을 저장하지 않으므로 null이다."""
        if state_after is None:
            return {"conditionsAfter": None, "maskedPathsAfter": None, "maskedPathsChanged": None}
        before = _flatten(self.state.get("conditions") or {})
        after = _flatten(state_after.get("conditions") or {})
        masked = (before.keys() | after.keys()) - VALUE_PATHS
        return {
            "conditionsAfter": {p: v for p, v in after.items() if p in VALUE_PATHS},
            "maskedPathsAfter": sorted(after.keys() - VALUE_PATHS),
            "maskedPathsChanged": sorted(p for p in masked if before.get(p) != after.get(p)),
        }


def _flatten(conditions: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """{"budget": {"depositMaxKrw": 1}} → {"budget.depositMaxKrw": 1}. 없는 값(null)은 뺀다."""
    flat: dict[str, Any] = {}
    for name, value in conditions.items():
        if isinstance(value, dict):
            flat |= _flatten(value, f"{prefix}{name}.")
        elif value is not None:
            flat[f"{prefix}{name}"] = value
    return flat


def _error_name(error: BaseException) -> str:
    """오류 코드나 종류만 남긴다. 오류 문구에는 사용자가 말한 값이 섞일 수 있다."""
    return error.code if isinstance(error, JipgeError) else type(error).__name__
