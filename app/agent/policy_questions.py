"""지원정책 자격을 판정한 뒤, 다음에 물을 조건을 고른다. (Part: 에이전트 / 담당: 소민)

판정에 쓰는 조건은 많다. 한꺼번에 묻지 않고, 채팅이 알아듣는 것만 몇 개씩 묻는다.
판정은 규칙 엔진이 한다. 여기서는 결과를 읽기만 하고 "받을 수 있어요"라고 말하지 않는다.
"""

import re
from typing import Any

from app.agent.cards import FIELD_LABELS

MAX_QUESTIONS = 3  # 한 번에 묻는 조건 수

# 묻는 순서와 답변 예시. 함께 답하기 쉬운 것끼리 세 개씩 둔다.
# 채팅에서 뽑을 수 있는 조건(intent.py의 SlotPath)만 넣는다. 못 알아듣는 것을 물으면 안 된다
BIRTH_DATE = "conditions.person.birthDate"
MONTHLY_RENT = "conditions.lease.monthlyRentKrw"
TENURE = "conditions.lease.tenureType"
QUESTIONS = {
    BIRTH_DATE: "1999년생이야",
    "conditions.person.livesWithParents": "부모님과 따로 살아",
    "conditions.household.size": "가구원은 1명이야",
    "conditions.asset.ownsHome": "집은 없어",
    "conditions.income.householdMonthlyKrw": "월급은 200만원",
    "conditions.lease.sigunguCode": "지금 관악구에 살아",
    "conditions.lease.depositKrw": "지금 집 보증금은 1000만원",
    MONTHLY_RENT: "지금 집 월세는 50만원",
    TENURE: "지금 집은 월세야",
}

# "30세", "만 29살이야", "서른 살". 나이만으로는 태어난 해가 둘 중 어느 쪽인지 알 수 없다
AGE = re.compile(
    r"(?:만|나는|난|저는|전|나이는)*(?:\d{1,2}|열\S?|스물\S{0,2}|스무|서른\S{0,2}|마흔\S{0,2})"
    r"(?:세|살)(?:이야|야|이에요|예요|입니다|이요|요)?"
)
ASK_BIRTH_YEAR_TEXT = (
    "나이만으로는 생일이 지났는지 알 수 없어 아직 반영하지 않았어요. "
    "태어난 연도로 알려 주세요. 예: '1999년생이야'"
)

# 답변에 적는 조건 이름. 자세한 기준은 카드에 있다 (policy_judge_eligibility 명세 6.2절)
CONDITION_NAMES = {
    "AGE": "나이",
    "RESIDENCE_REGION": "서울 거주",
    "LIVING_INDEPENDENTLY": "부모와 따로 거주",
    "HOUSEHOLD_TYPE": "가구 유형",
    "TENURE": "월세 거주",
    "PUBLIC_RENTAL": "공공임대 아님",
    "RENT_LIMIT": "보증금·월세 한도",
    "LANDLORD_RELATION": "집주인이 가족이 아님",
    "CONTRACT_HOLDER": "본인 명의 계약",
    "HOME_OWNERSHIP": "무주택",
    "INCOME": "소득",
    "ASSET": "재산",
    "CAR_VALUE": "자동차 가액",
    "ORIGIN_HOUSEHOLD": "부모 소득·재산",
    "BASIC_LIVELIHOOD": "기초생활수급자 아님",
    "DUPLICATE_BENEFIT": "다른 월세 지원을 받지 않음",
}


def choose_questions(result: dict[str, Any]) -> list[str]:
    """다음에 물을 조건의 경로. 이미 맞지 않는 정책에만 필요한 조건은 묻지 않는다."""
    undecided = {
        policy["policy_id"]
        for policy in result["data"]["policies"]
        if policy["eligibility_status"] == "NEED_MORE_INFO"
    }
    needed = {
        field["path"] for field in result["missing_fields"] if undecided & set(field["required_by"])
    }
    if MONTHLY_RENT in needed:
        needed.discard(TENURE)  # 월세를 말하면 전월세도 알 수 있다(tool_inputs.py)
    return [path for path in QUESTIONS if path in needed][:MAX_QUESTIONS]


def describe_undecided(result: dict[str, Any], birth_year: int | None = None) -> str:
    """판정이 끝나지 않았을 때의 답변. 지금까지의 결과를 말하고 다음 조건을 묻는다.

    birth_year는 이미 저장된 출생연도다. 그래도 생년월일이 부족하면 생일이 필요한 것이다.
    """
    policies = result["data"]["policies"]
    if any(_names(policy, "PASS") or _names(policy, "FAIL") for policy in policies):
        lines = [_describe_policy(policy) for policy in policies]
    else:
        lines = ["지금 아는 내용만으로는 아직 판정할 수 있는 조건이 없어요."]
    paths = choose_questions(result)
    if not paths:
        # 같은 이름의 조건도 정책마다 기준이 다르다. 섞으면 통과한 조건이 남은 것처럼 보인다
        lines.append("\n남은 조건은 직접 확인해 주세요.")
        lines += [
            f"- {policy['policy_name']}: {', '.join(_names(policy, 'UNKNOWN'))}"
            for policy in policies
            if policy["eligibility_status"] == "NEED_MORE_INFO"
        ]
        lines.append("자세한 기준은 카드의 '조건별 판정'에 있어요.")
        return "\n".join(lines)
    lines.append(f"\n{ask_questions(paths, birth_year)}")
    return "\n".join(lines)


def ask_questions(paths: list[str], birth_year: int | None = None) -> str:
    """조건을 묻는 글. 물은 뒤 "응"이라고만 답했을 때 다시 묻는 데도 쓴다."""
    labels, examples = FIELD_LABELS | {BIRTH_DATE: "출생연도"}, dict(QUESTIONS)
    if birth_year is not None:
        labels[BIRTH_DATE] = "생년월일(올해 만 30세가 되는 생일에 따라 기준이 달라져요)"
        examples[BIRTH_DATE] = f"{birth_year}년 3월 5일생이야"
    names = ", ".join(labels[path] for path in paths)
    example = ", ".join(examples[path] for path in paths)
    return f"이어서 확인하려면 알려 주세요: {names}\n아는 것만 답해 주셔도 돼요. 예: '{example}'"


def says_only_age(text: str) -> bool:
    return AGE.fullmatch(re.sub(r"[^\w]", "", text)) is not None


def _names(policy: dict[str, Any], result: str) -> list[str]:
    """정책의 조건 중 결과가 result(PASS·FAIL·UNKNOWN)인 것의 이름."""
    return [
        CONDITION_NAMES.get(condition["condition_id"], condition["criterion_text"])
        for condition in policy["conditions"]
        if condition["result"] == result
    ]


def _describe_policy(policy: dict[str, Any]) -> str:
    """정책 하나의 지금까지 결과. 개수와 이름은 판정 결과에서 그대로 센다(NFR-014)."""
    name, total = policy["policy_name"], len(policy["conditions"])
    failed, passed = _names(policy, "FAIL"), _names(policy, "PASS")
    if failed:
        return f"{name}: 기준에 맞지 않는 조건이 있어요({', '.join(failed)})."
    if not passed:
        return f"{name}: 조건 {total}개를 아직 확인하지 못했어요."
    if len(passed) == total:
        return f"{name}: 조건 {total}개가 모두 기준에 맞아요."
    return f"{name}: 조건 {total}개 중 {len(passed)}개가 기준에 맞아요({', '.join(passed)})."
