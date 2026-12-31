"""등기부 추출값 검사: 필수 항목, 발급일 경고. (ai #61, 담당: 화영)

추출값(fields[])의 모양은 설계서 4.1·4.2절을 따른다.
    { key, value, source: PDF_TEXT | OCR | USER, status: EXTRACTED | EMPTY | EDITED }

- 필수 항목(발급일·주소·소유자)이 비어 있으면 분석할 수 없다.(REQ-042)
- 발급일이 1개월을 넘으면 경고만 하고 분석은 할 수 있다.(D-20)
- 사용자가 확인·수정한 값은 source=USER, status=EDITED로 바꿔 넣는다.(#63)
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
STATUS_EDITED = "EDITED"
SOURCE_USER = "USER"

ISSUED_DATE_WARNING_MONTHS = 1  # 발급 1개월 초과면 경고 (D-20)


def missing_required(fields: list[dict[str, Any]]) -> list[str]:
    """비어 있는 필수 항목 key 목록.

    소유자는 이름이 하나도 없으면, 발급일은 날짜로 읽을 수 없으면 비어 있는 것으로 본다.
    """
    by_key = {f.get("key"): f for f in fields}
    missing = []
    for key in REQUIRED_KEYS:
        item = by_key.get(key)
        if (
            item is None
            or item.get("status") == STATUS_EMPTY
            or item.get("value") in (None, "", [])
            or (key == "owners" and not any(e.get("holder") for e in item["value"]))
            or (key == "issuedDate" and not _is_date(item["value"]))
        ):
            missing.append(key)
    return missing


def _is_date(value: Any) -> bool:
    """YYYY-MM-DD 날짜인지. 결과를 저장할 때 이 형식이 아니면 Spring이 거절한다."""
    try:
        # fromisoformat은 "20261215"도 받는다. 다시 글자로 바꿔 같은지까지 본다
        return date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def _same_value(old: Any, new: Any) -> bool:
    """값이 같은지 본다. 등기 목록은 비어 있는 칸(None)이 있든 없든 같게 본다."""
    if isinstance(old, list) and isinstance(new, list):
        old, new = (
            [{k: v for k, v in e.items() if v is not None} for e in entries]
            for entries in (old, new)
        )
    return old == new


def _drop_blank_entries(value: Any) -> Any:
    """등기 목록에서 빈 줄(내용이 하나도 없는 등기)을 뺀다. 빈 줄을 등기로 세면 위험으로 판정된다.

    빈 줄만 있었으면 None(읽지 못함)으로 둔다. 빈 목록으로 두면 확인하지 않은 항목이
    "해당 없음"이 된다.
    """
    if not isinstance(value, list) or not value:
        return value
    # 유형만 있고 실제 등기 내용이 없다면 빈 항목으로 취급
    content_keys = [k for k in ENTRY_KEYS if k != "holderType"]
    return [e for e in value if any(e.get(k) is not None for k in content_keys)] or None


def apply_updates(fields: list[dict[str, Any]], updates: dict[str, Any]) -> list[dict[str, Any]]:
    """사용자가 보낸 값(key → 값)을 추출값에 반영한다. 원래 목록은 바꾸지 않는다.

    값이 그대로면 source·status도 그대로 둔다. 화면이 전체 항목을 보내도 고친 것만 EDITED가 된다.
    비운 값(None)은 EMPTY다. 빈 목록은 "해당 없음"이라 EDITED다(설계서 4.2절).
    """
    # 변경 항목을 바로 찾기 위해서 딕셔너리로 변환
    by_key = {f["key"]: f for f in fields}
    for key, value in updates.items():
        value = _drop_blank_entries(value)
        old = by_key.get(key)
        if old is not None and _same_value(old.get("value"), value):
            # 읽지 못한 항목도 값이 없는 채로 오면 그대로 둔다
            continue
        by_key[key] = {
            "key": key,
            "value": value,
            "source": SOURCE_USER,
            "status": STATUS_EMPTY if value is None else STATUS_EDITED,
        }
    # 다시 원래 형태의 리스트로 되돌리기
    return list(by_key.values())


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
