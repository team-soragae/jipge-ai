"""등기부 항목 판정과 전체 등급 집계. (ai #110, 담당: 화영)

사용자가 확인한 등기부 추출값(fields[], 설계서 4.2절)으로 항목별 위험을 판정하고
전체 등급을 계산한다. LLM 없이 규칙으로만 판정한다(NFR-014).

판정 (설계서 7.2절)
    경매·압류·가압류·가등기·임차권등기 1건 이상 → SIGNAL
    신탁·근저당·전세권 1건 이상              → CHECK_NEEDED
    0건(해당 없음)                           → NO_SIGNAL
    읽지 못함(EMPTY)                          → UNKNOWN ("해당 없음"으로 보지 않는다)

집계 (설계서 7.3절)
    UNKNOWN은 빼고, SIGNAL이 하나라도 있으면 SIGNAL,
    아니고 CHECK_NEEDED가 있으면 CHECK_NEEDED, 나머지는 NO_SIGNAL.
    단, 등기부 항목을 하나라도 읽지 못했으면 NO_SIGNAL로 두지 않고 CHECK_NEEDED로 올린다.
    "안전"이라는 표현은 쓰지 않는다(D-22).

말소된 사항은 추출 단계에서 이미 빠져 있다(설계서 4.3절).
보증금 비율(DEPOSIT_RATIO)은 시세 조회와 함께 따로 판정하고, 이 모듈의 aggregate()로 같이 집계한다.
건축물 확인 항목(BUILDING_USE·ADDRESS_MATCH, building/building_checks.py)도 같이 집계한다.

호출 흐름
    judge_registry(fields)        항목 8개 판정 → list[Finding]
     └─ _judge_item(rule, field)  항목 하나
    aggregate(findings)           전체 등급과 개수 → RiskSummary
"""

from dataclasses import dataclass, field, replace
from typing import Any

from app.domains.contract.risk.masking import mask_holder

# 규칙 버전. 판정표나 기준값을 바꾸면 올린다(설계서 7.4절)
RULE_VERSION = "risk-rules-2026.12-v1"

# 항목 결과 (테이블 정의서 risk_analyses.overall_level + UNKNOWN)
LEVEL_NO_SIGNAL = "NO_SIGNAL"  # 위험 신호 없음
LEVEL_CHECK_NEEDED = "CHECK_NEEDED"  # 확인 필요
LEVEL_SIGNAL = "SIGNAL"  # 위험 신호 있음
LEVEL_UNKNOWN = "UNKNOWN"  # 확인 불가. 전체 등급 계산에서 뺀다

# 등기부 구역
SECTION_GAPGU = "GAPGU"  # 갑구(소유권에 관한 사항)
SECTION_EULGU = "EULGU"  # 을구(소유권 외 권리)

# 추출값 상태 (설계서 4.2절)
FIELD_EMPTY = "EMPTY"  # 읽지 못함
FIELD_EDITED = "EDITED"  # 사용자가 고침


@dataclass(frozen=True)
class RegistryRule:
    """등기부 항목 하나의 판정 규칙."""

    code: str  # 판정 항목 코드
    field_key: str  # 추출값 fields[].key
    section: str  # 등기부 구역
    level_if_exists: str  # 1건 이상일 때 결과
    action_key: str  # 권장 확인 조치


# 설계서 7.2절 판정표. 이 순서가 보고서·카드의 기본 순서다
REGISTRY_RULES: tuple[RegistryRule, ...] = (
    # 경매개시결정
    RegistryRule("AUCTION", "auctions", SECTION_GAPGU, LEVEL_SIGNAL, "AVOID_OR_EXPERT_CHECK"),
    # 압류
    RegistryRule(
        "SEIZURE", "seizures", SECTION_GAPGU, LEVEL_SIGNAL, "CHECK_CANCELLATION_BEFORE_CONTRACT"
    ),
    # 가압류
    RegistryRule(
        "PROVISIONAL_SEIZURE",
        "provisionalSeizures",
        SECTION_GAPGU,
        LEVEL_SIGNAL,
        "CHECK_CANCELLATION_BEFORE_CONTRACT",
    ),
    # 가등기
    RegistryRule(
        "PROVISIONAL_REGISTRATION",
        "provisionalRegistrations",
        SECTION_GAPGU,
        LEVEL_SIGNAL,
        "CHECK_OWNERSHIP_TRANSFER_RISK",
    ),
    # 임차권등기
    RegistryRule(
        "LEASE_REGISTRATION",
        "leaseRegistrations",
        SECTION_EULGU,
        LEVEL_SIGNAL,
        "CHECK_PREVIOUS_DEPOSIT_RETURN",
    ),
    # 신탁
    RegistryRule("TRUST", "trusts", SECTION_GAPGU, LEVEL_CHECK_NEEDED, "CHECK_TRUST_CONSENT"),
    # 근저당
    RegistryRule(
        "MORTGAGE", "mortgages", SECTION_EULGU, LEVEL_CHECK_NEEDED, "CHECK_MORTGAGE_BALANCE"
    ),
    # 전세권
    RegistryRule(
        "JEONSE_RIGHT", "jeonseRights", SECTION_EULGU, LEVEL_CHECK_NEEDED, "CHECK_SENIOR_JEONSE"
    ),
)


@dataclass(frozen=True)
class Evidence:
    """판정 근거 한 건(등기 한 줄). 권리자 이름은 마스킹한 값이다."""

    section: str  # 등기부 구역. GAPGU(갑구: 소유권) / EULGU(을구: 소유권 외 권리)
    rank_no: str  # 순위번호. 부기등기(예: "3-1")가 있어 문자열
    registered_at: str  # 접수일 (YYYY-MM-DD)
    holder_masked: str  # 권리자 (마스킹 처리됨)


@dataclass(frozen=True)
class Finding:
    """항목 하나의 판정 결과."""

    code: str  # 판정 항목 (예: AUCTION, MORTGAGE)
    level: str  # 결과. NO_SIGNAL / CHECK_NEEDED / SIGNAL / UNKNOWN
    reason_code: str  # 결과 이유. CONTRACT_<code>_EXISTS / _NONE / _UNREADABLE
    evidence: tuple[Evidence, ...] = ()  # 근거가 된 등기 목록. 해당 없음·확인 불가면 비어 있음
    values: dict[str, Any] | None = None  # 설명용 값 (예: 근저당 채권최고액 합계)
    action_key: str | None = None  # 권장 확인 조치. 위험 신호 없음·확인 불가면 없음


@dataclass(frozen=True)
class Counts:
    """항목 결과별 개수. risk_analyses의 개수 컬럼과 카드 counts에 쓴다."""

    signal: int = 0  # 위험 신호 있음(SIGNAL) 항목 수
    check_needed: int = 0  # 확인 필요(CHECK_NEEDED) 항목 수
    unknown: int = 0  # 확인 불가(UNKNOWN) 항목 수. 전체 등급 계산에서는 빠짐


@dataclass(frozen=True)
class RiskSummary:
    """전체 등급과 개수. (위험분석 요약)"""

    overall_level: str  # 전체 등급. NO_SIGNAL / CHECK_NEEDED / SIGNAL (UNKNOWN 없음)
    counts: Counts = field(default_factory=Counts)  # 항목 결과별 개수
    registry_unread: bool = False  # 등기부 항목 중 읽지 못한 것이 있는지


# entry: 추출 항목(fields[]의 원소) 안의 등기 한 건. 예: 근저당 1번
def _evidence(rule: RegistryRule, entry: dict[str, Any]) -> Evidence:
    return Evidence(
        section=rule.section,
        rank_no=str(entry.get("rankNo") or ""),
        registered_at=str(entry.get("registeredAt") or ""),
        holder_masked=mask_holder(entry.get("holder"), entry.get("holderType")),
    )


def _max_claim_total(entries: list[dict[str, Any]]) -> int | None:
    """근저당 채권최고액 합계(원). 금액을 모르는 근저당이 하나라도 있으면 None."""

    # entries: 지금 판정하는 항목의 등기 목록 (예: MORTGAGE면 근저당 목록)
    amounts = [entry.get("maxClaimKrw") for entry in entries]
    # bool은 int의 하위 타입이라 따로 막는다
    if any(not isinstance(a, int) or isinstance(a, bool) for a in amounts):
        return None
    return sum(amounts)


def _judge_item(rule: RegistryRule, item: dict[str, Any] | None) -> Finding:
    """항목 하나를 판정한다. item은 fields[]의 원소, 없으면 None."""
    value = item.get("value") if item else None
    # 항목이 없거나, 읽지 못했거나, 목록이 아니면 확인 불가(reasonCode: _UNREADABLE)
    # "해당 없음"으로 보지 않는다
    if item is None or item.get("status") == FIELD_EMPTY or not isinstance(value, list):
        return Finding(rule.code, LEVEL_UNKNOWN, f"CONTRACT_{rule.code}_UNREADABLE")

    if not value:
        # 빈 목록 + 읽음(EXTRACTED·EDITED) = 해당 없음
        return Finding(rule.code, LEVEL_NO_SIGNAL, f"CONTRACT_{rule.code}_NONE")
    # 목록에 등기 한 건의 모양이 아닌 값이 섞여 있으면 판정할 수 없다
    # 걸러 내고 판정하면 실제 등기를 빠뜨려 "해당 없음"이 될 수 있다
    if not all(isinstance(entry, dict) for entry in value):
        return Finding(rule.code, LEVEL_UNKNOWN, f"CONTRACT_{rule.code}_UNREADABLE")
    entries: list[dict[str, Any]] = value

    values = None
    if rule.code == "MORTGAGE":
        # 보증금 비율 계산과 "왜 확인 필요인지" 설명에 쓴다(설계서 2.3·7.2.1절)
        values = {"maxClaimTotalKrw": _max_claim_total(entries)}

    return Finding(
        code=rule.code,
        level=rule.level_if_exists,
        reason_code=f"CONTRACT_{rule.code}_EXISTS",
        evidence=tuple(_evidence(rule, entry) for entry in entries),
        values=values,
        action_key=rule.action_key,
    )


def judge_registry(fields: list[dict[str, Any]]) -> list[Finding]:
    """등기부 추출값(fields[])으로 항목 8개를 판정한다. 판정표 순서대로 돌려준다."""
    by_key = {f.get("key"): f for f in fields if isinstance(f, dict)}
    findings = [_judge_item(rule, by_key.get(rule.field_key)) for rule in REGISTRY_RULES]
    return [_drop_partial_total(finding, by_key) for finding in findings]


def _drop_partial_total(finding: Finding, by_key: dict[str, Any]) -> Finding:
    """을구를 다 읽지 못했으면 근저당 합계를 비운다. 놓친 근저당이 있으면 비율이 낮게 나온다.

    사용자가 근저당 목록을 고쳤으면(EDITED) 원본을 보고 확인한 값이라 그대로 쓴다.
    """
    if finding.code != "MORTGAGE" or finding.level != LEVEL_CHECK_NEEDED:
        return finding
    if by_key["mortgages"].get("status") == FIELD_EDITED:
        return finding
    # 을구를 끝까지 읽지 못하면 추출 단계에서 나머지 을구 항목이 EMPTY가 된다(설계서 4.3절)
    others = (by_key.get(key) for key in ("jeonseRights", "leaseRegistrations"))
    if any(item is not None and item.get("status") == FIELD_EMPTY for item in others):
        return replace(finding, values={"maxClaimTotalKrw": None})
    return finding


def aggregate(findings: list[Finding]) -> RiskSummary:
    """항목 결과로 전체 등급과 개수를 계산한다.

    보증금 비율·건축물 확인 항목도 같이 넣어서 부른다.
    """
    levels = [f.level for f in findings]
    counts = Counts(
        signal=levels.count(LEVEL_SIGNAL),
        check_needed=levels.count(LEVEL_CHECK_NEEDED),
        unknown=levels.count(LEVEL_UNKNOWN),
    )
    # 시세나 건축물대장이 없는 UNKNOWN은 개수만 세고 등급 계산에서 뺀다(정책정의서 8절).
    # 등기부를 읽지 못한 것은 다르다. 압류가 있을 수도 있어 "위험 신호 없음"이라고 할 수 없다
    registry_codes = {rule.code for rule in REGISTRY_RULES}
    unread = any(f.code in registry_codes and f.level == LEVEL_UNKNOWN for f in findings)
    if counts.signal:
        overall = LEVEL_SIGNAL
    elif counts.check_needed or unread:
        overall = LEVEL_CHECK_NEEDED
    else:
        overall = LEVEL_NO_SIGNAL
    return RiskSummary(overall, counts, unread)
