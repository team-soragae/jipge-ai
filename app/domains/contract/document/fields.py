"""등기부 추출값 검사: 필수 항목, 발급일 경고. (ai #61, 담당: 화영)

추출값(fields[])의 모양은 설계서 4.1·4.2절을 따른다.
    { key, value, source: PDF_TEXT | OCR | USER, status: EXTRACTED | EMPTY | EDITED }

- 필수 항목(발급일·주소·소유자)이 비어 있으면 분석할 수 없다.(REQ-042)
- 발급일이 1개월을 넘으면 경고만 하고 분석은 할 수 있다.(D-20)
- 사용자가 확인·수정하는 기능은 #63에서 붙인다.
"""

from datetime import date
from typing import Any

# 추출 항목 key (설계서 4.1절)
SCALAR_KEYS = ("issuedDate", "uniqueNo", "address", "buildingUse", "exclusiveArea")
LIST_KEYS = (
    "owners",
    "provisionalSeizures",
    "seizures",
    "auctions",
    "trusts",
    "provisionalRegistrations",
    "mortgages",
    "jeonseRights",
    "leaseRegistrations",
)
REQUIRED_KEYS = ("issuedDate", "address", "owners")  # 발급일·주소·소유자 (REQ-042)

# 추출 항목 하나에 저장하는 키와, 목록 항목의 등기 한 건에 저장하는 키 (설계서 4.1·4.2절)
FIELD_ITEM_KEYS = ("key", "value", "source", "status")
ENTRY_KEYS = ("rankNo", "registeredAt", "holder", "holderType", "maxClaimKrw")

STATUS_EXTRACTED = "EXTRACTED"
STATUS_EMPTY = "EMPTY"

ISSUED_DATE_WARNING_MONTHS = 1  # 발급 1개월 초과면 경고 (D-20)


def missing_required(fields: list[dict[str, Any]]) -> list[str]:
    """비어 있는 필수 항목 key 목록. 소유자는 빈 목록도 비어 있는 것으로 본다."""
    by_key = {f.get("key"): f for f in fields}
    missing = []
    for key in REQUIRED_KEYS:
        item = by_key.get(key)
        if (
            item is None
            or item.get("status") == STATUS_EMPTY
            or item.get("value") in (None, "", [])
        ):
            missing.append(key)
    return missing


def _months_before(day: date, months: int) -> date:
    """day에서 months개월 전 날짜. 그 달에 같은 날이 없으면 말일로 맞춘다(3/31 → 2/28)."""
    # 월을 숫자로 변환하여 계산
    month_index = day.year * 12 + day.month - 1 - months
    # 계산한 숫자를 연도와 월로 분리
    year, month = divmod(month_index, 12)
    month += 1
    # 날짜 유효성 체크
    for last_day in (31, 30, 29, 28):
        try:
            return date(year, month, min(day.day, last_day))
        except ValueError:
            continue
    raise ValueError(day)  # 도달하지 않는다


def issued_date_warning(fields: list[dict[str, Any]], today: date) -> bool:
    """발급일이 1개월을 넘었으면 True.

    발급일이 없거나 형식이 틀리면 False다. 그 경우는 필수 항목 검사가 맡는다.
    """

    # 발급일 항목 찾기
    item = next((f for f in fields if f.get("key") == "issuedDate"), None)
    value = item.get("value") if item else None
    if not isinstance(value, str):
        return False
    try:
        # 문자열을 날짜 객체로 변환
        issued = date.fromisoformat(value)
    except ValueError:
        return False
    return issued < _months_before(today, ISSUED_DATE_WARNING_MONTHS)


def keep_known_fields(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """정해진 항목·키만 남긴다. 위험 비교에 쓰지 않는 값은 임시 저장소에 넣지 않는다(설계서 11.1절).

    OCR(#60)이 판독 원문·신뢰도 같은 값을 덧붙여도 저장하지 않는다.
    """
    known_keys = (*SCALAR_KEYS, *LIST_KEYS)
    kept = []
    for item in fields:
        if not isinstance(item, dict) or item.get("key") not in known_keys:
            continue
        item = {k: item[k] for k in FIELD_ITEM_KEYS if k in item}
        value = item.get("value")
        # 등기 한 건은 딕셔너리여야 한다. 문자열(판독 원문 등)은 버린다.
        # 목록이 아닌 값은 빈 목록으로 둔다. 읽지 못한 값(None)은 그대로 둔다
        # 소유자가 비면 필수 항목 검사가 알려 준다
        if item["key"] in LIST_KEYS and value is not None:
            item["value"] = (
                [
                    {k: entry[k] for k in ENTRY_KEYS if k in entry}
                    for entry in value
                    if isinstance(entry, dict)
                ]
                if isinstance(value, list)
                else []
            )
        kept.append(item)
    return kept
