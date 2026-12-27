"""건축물 확인 항목: 용도 확인, 등기부 주소 일치. (ai #102, 담당: 화영)

건축물대장(resolve_building() 결과)과 등기부 추출값, 업로드 입력값으로 판정한다.
LLM 없이 규칙으로만 판정하고(NFR-014), 결과는 등기부 항목과 같은 Finding이라
risk_rules.aggregate()에 같이 넣어 전체 등급을 계산한다.

용도 확인 (BUILDING_USE)
    주거(아파트·연립·다세대·단독·다가구·다중주택·오피스텔) → NO_SIGNAL
    비주거(근린생활시설·업무·판매·기타 용도)                → CHECK_NEEDED
    한 호실에 주거·비주거가 섞임                           → CHECK_NEEDED
    건물·호실을 확정하지 못함, 용도가 비어 있음            → UNKNOWN
    집합건물인데 호실 용도를 조회하지 못했거나 비어 있음   → UNKNOWN

등기부 주소 일치 (ADDRESS_MATCH)
    등기부 주소와 비교 대상에 둘 다 있는 것만 비교한다.
        동·호:  등기부 주소의 동·호 ↔ 업로드 때 입력한 동·호
        지번:   등기부 주소의 시도·시군구·법정동·지번 ↔ 건축물대장 대지위치(platPlc)
        도로명: 등기부 주소의 시도·시군구·도로명·건물번호 ↔ 업로드 표시 주소
    지번·도로명은 앞의 지역(시도·시군구, 지번은 법정동까지)도 같아야 같다고 본다.
    같은 지번·도로명이 다른 동네에도 있기 때문이다(예: 여러 도시의 '중앙로 12').
    시도·시군구를 읽지 못하면 그 부분은 비교하지 않는다("같음"으로 치지 않는다).
    세종특별자치시는 시군구가 없어 시도만 확인한다.

    하나라도 다르면 SIGNAL. 위치(지번·도로명)를 못 읽었어도 호수가 다르면 다른 호실이다.
    다른 것이 지번뿐이고 여러 필지에 걸친 건물이면 CHECK_NEEDED.
    여러 필지: 건축물대장 외필지 수가 1 이상이거나 등기부 주소에 '외 N필지'가 있음.
    위치(지번·도로명)를 하나 이상 비교했고 모두 같으면 NO_SIGNAL.
    위치를 비교하지 못했으면 동·호가 같아도 UNKNOWN. 흔한 동·호 번호만으로는 같은 집이라 할 수 없다.
    결과에는 비교한 종류 코드만 담고 동·호·주소 원문은 담지 않는다.

참고 안내 (등급 없음. 집계에 넣지 않고 보고서에만 보여 준다)
    OFFICETEL     오피스텔이라 전입신고·주거용 사용 여부 확인 안내
    BASEMENT      계약 호실이 지하층 (집합건물 전유부로 확인한 경우만)
    MULTI_TENANT  다가구·다중주택이라 선순위 임차인 확인 안내

호출 흐름
    check_building(resolved, registry_fields, address=, dong=, ho=)
     ├─ judge_building_use(resolved)                         → Finding
     │   └─ _use_types(resolved)                             호실(집합) 또는 건물 용도 유형
     ├─ judge_address_match(registry_fields, resolved, ...)  → Finding
     │   └─ _compare_address(...)                            비교한 종류, 다른 종류
     │       ├─ _jibun(text)                                 지역 + 지번
     │       └─ _road(text)                                  지역 + 도로명 + 건물번호
     └─ building_notes(resolved)                             → 참고 안내 코드 목록
"""

import re
from dataclasses import dataclass
from typing import Any

from app.domains.contract.building.address_normalizer import normalize_dong, normalize_ho
from app.domains.contract.building.building_analyzer import unit_purpose_type
from app.domains.contract.building.building_resolver import (
    APARTMENT,
    DETACHED,
    MULTI_FAMILY,
    MULTI_HOUSING,
    MULTIPLEX,
    OFFICETEL,
    OTHER,
    ROW_HOUSE,
    STATUS_OK,
    ResolveResult,
)
from app.domains.contract.risk.risk_rules import (
    LEVEL_CHECK_NEEDED,
    LEVEL_NO_SIGNAL,
    LEVEL_SIGNAL,
    LEVEL_UNKNOWN,
    Finding,
)

# ---------------------------------------------------------------------------
# 용도 확인
# ---------------------------------------------------------------------------

USE_CODE = "BUILDING_USE"
USE_ACTION_KEY = "CHECK_RESIDENTIAL_USE"  # 주거용으로 쓸 수 있는지(전입신고 등) 확인

# 주거 유형. 시세 대응표와 따로 둔다. 시세 표에 없는 유형이 생겨도 주거 판정은 바뀌지 않게 한다
RESIDENTIAL_TYPES = frozenset(
    {APARTMENT, ROW_HOUSE, MULTIPLEX, OFFICETEL, DETACHED, MULTI_FAMILY, MULTI_HOUSING}
)

# ---------------------------------------------------------------------------
# 등기부 주소 일치
# ---------------------------------------------------------------------------

ADDRESS_CODE = "ADDRESS_MATCH"
ADDRESS_ACTION_KEY = "CHECK_REGISTRY_ADDRESS"  # 계약할 주소의 등기부가 맞는지 확인
MULTI_LOT_ACTION_KEY = "CHECK_REGISTRY_LOT"  # 여러 필지 건물이라 등기부 지번 확인

# 등기부 주소의 '외 N필지'. 여러 필지에 걸친 건물이다 (예: "서교동 9999-1 외 2필지")
_EXTRA_LOT_PATTERN = re.compile(r"외\s*[0-9]+\s*필지")

# 비교 종류 (values의 compared·different에 담는 코드)
PART_DONG = "DONG"
PART_HO = "HO"
PART_JIBUN = "JIBUN"
PART_ROAD = "ROAD"
# 부동산 위치를 확인하는 비교. 이 중 하나는 비교해야 "같은 주소"라고 판정한다
LOCATION_PARTS = frozenset({PART_JIBUN, PART_ROAD})

REGISTRY_ADDRESS_KEY = "address"  # 등기부 추출값 fields[].key (설계서 4.1절)
FIELD_EMPTY = "EMPTY"  # 읽지 못함

# 시도 이름 → 짧은 이름. 등기부는 '서울특별시', 입력은 '서울'처럼 다르게 쓸 수 있어 맞춘다
SIDO_NAMES: dict[str, tuple[str, ...]] = {
    "서울": ("서울특별시", "서울시"),
    "부산": ("부산광역시", "부산시"),
    "대구": ("대구광역시", "대구시"),
    "인천": ("인천광역시", "인천시"),
    "광주": ("광주광역시", "광주시"),
    "대전": ("대전광역시", "대전시"),
    "울산": ("울산광역시", "울산시"),
    "세종": ("세종특별자치시", "세종시"),
    "경기": ("경기도",),
    "강원": ("강원특별자치도", "강원도"),
    "충북": ("충청북도",),
    "충남": ("충청남도",),
    "전북": ("전북특별자치도", "전라북도"),
    "전남": ("전라남도",),
    "경북": ("경상북도",),
    "경남": ("경상남도",),
    "제주": ("제주특별자치도", "제주도"),
}
_SIDO_BY_NAME = {name: short for short, names in SIDO_NAMES.items() for name in (short, *names)}
SIDO_WITHOUT_SIGUNGU = "세종"  # 시군구가 없는 시도
# 시군구 이름 (예: 마포구, 수원시, 가상군). 시도 바로 뒤에 한두 개 온다(수원시 영통구)
_SIGUNGU_PATTERN = re.compile(r"[가-힣]+(?:시|군|구)")

# 등기부 주소에서 뽑는 부분. 확실한 모양만 잡고, 못 잡으면 그 부분은 비교하지 않는다
# 동: "101동", "제101동", "A동". 한 글자 한글 동(가동)은 법정동 이름(명동 등)과 헷갈려 잡지 않는다
_DONG_PATTERN = re.compile(
    r"(?<![0-9A-Za-z가-힣])(?:제\s*)?([0-9]+[A-Za-z]?|[A-Za-z]+)\s*동(?![가-힣])"
)
# 호: "1203호", "제1203호", "지하101호", "B101호"
_HO_PATTERN = re.compile(
    r"(?<![0-9A-Za-z])(?:제\s*)?((?:지하|B)?\s*[0-9]+[A-Za-z]?)\s*호(?![가-힣])"
)
# 지번: 법정동·리·가 이름 뒤의 "123-4", "산 12", "123번지". 뒤에 호·층·동이 오면 지번이 아니다
_JIBUN_PATTERN = re.compile(
    r"([가-힣][가-힣0-9]*(?:동|리|가))\s+(산\s*)?([0-9]+)(?:\s*-\s*([0-9]+))?(?:\s*번지)?"
    r"(?![0-9가-힣-])(?!\s*(?:호|층|동))"
)
# 도로명: "월드컵로 999", "월드컵로12길 34-1". 뒤에 호·층·동이 오면 건물번호가 아니다
_ROAD_PATTERN = re.compile(
    r"([가-힣0-9]*[가-힣][가-힣0-9]*(?:로|길))\s*([0-9]+)(?:\s*-\s*([0-9]+))?"
    r"(?![0-9가-힣-])(?!\s*(?:호|층|동))"
)

# ---------------------------------------------------------------------------
# 참고 안내
# ---------------------------------------------------------------------------

NOTE_OFFICETEL = "OFFICETEL"
NOTE_BASEMENT = "BASEMENT"
NOTE_MULTI_TENANT = "MULTI_TENANT"

# 다른 세입자가 여럿 사는 일반건축물. 선순위 보증금이 등기부에 나오지 않는다
MULTI_TENANT_TYPES = frozenset({MULTI_FAMILY, MULTI_HOUSING})


@dataclass(frozen=True)
class BuildingChecks:
    """건축물 확인 결과."""

    findings: tuple[Finding, ...]  # BUILDING_USE, ADDRESS_MATCH. aggregate()에 같이 넣는다
    notes: tuple[str, ...] = ()  # 등급 없는 참고 안내 코드. 집계에 넣지 않는다


# ---------------------------------------------------------------------------
# 용도 확인
# ---------------------------------------------------------------------------


def _purpose_text(purpose: dict[str, Any]) -> str:
    """용도 이름 + 기타용도. 비어 있으면 ''."""
    return f"{purpose.get('name') or ''} {purpose.get('etc') or ''}".strip()


def _building_purpose_text(resolved: ResolveResult) -> str:
    """표제부 주용도 이름 + 기타용도. 비어 있으면 ''."""
    return _purpose_text((resolved.building or {}).get("purpose") or {})


def _use_types(resolved: ResolveResult) -> set[str]:
    """계약 대상의 용도 유형 집합. 정할 수 없으면 빈 집합.

    집합건물은 호실 용도를 따른다(호실 용도 분류는 시세 유형과 같다, 설계서 7.1.1절).
    호실 용도가 '공동주택'처럼 종류가 드러나지 않으면 주거로 보고 건물 유형으로 바꾼다.
    빼 버리면 '공동주택 + 근린생활시설' 호실이 섞임이 아니라 비주거로 나온다.
    호실 용도를 조회하지 못했거나 모두 비어 있으면 빈 집합(확인 불가)이다.
    건물 유형으로 대신하면 주상복합의 상가 호실이 주거로 나올 수 있다.
    (시세는 대략적인 유형만 맞으면 되어 이때 건물 유형으로 대신한다. 여기서는 대신하지 않는다)
    일반건축물은 호실 대장이 없어 건물 유형을 쓴다.
    """
    building_type = resolved.building_type
    if resolved.is_collective:
        # 종류가 드러나지 않는 주거 용도의 대신 값. 건물이 주거 유형이 아니면(상가 건물의
        # 주거 호실 등) 건물 유형을 쓸 수 없어 resolver 규칙과 같이 다세대로 본다
        generic_type = building_type if building_type in RESIDENTIAL_TYPES else MULTIPLEX
        unit_types = set()
        for purpose in (resolved.unit or {}).get("purposes") or []:
            unit_type = unit_purpose_type(purpose)
            if unit_type:
                unit_types.add(unit_type)
            elif _purpose_text(purpose):  # '공동주택' 같은 이름. 빈 용도는 뺀다
                unit_types.add(generic_type)
        return unit_types
    return {building_type} if building_type else set()


def judge_building_use(resolved: ResolveResult) -> Finding:
    """계약 대상(호실 또는 건물)의 용도가 주거인지 판정한다."""
    unreadable = Finding(USE_CODE, LEVEL_UNKNOWN, f"CONTRACT_{USE_CODE}_UNREADABLE")
    if resolved.status != STATUS_OK:
        return unreadable

    types = _use_types(resolved)
    # 기타(OTHER)는 용도 이름이 규칙에 없을 때 붙는다. 용도가 아예 비어 있으면 판정할 수 없다
    if not types or (OTHER in types and not _building_purpose_text(resolved)):
        return unreadable

    values = {"buildingType": resolved.building_type, "useTypes": sorted(types)}
    # 용도가 전부 주거 유형 안에 들어 있으면(<=: 부분집합) 주거
    if types <= RESIDENTIAL_TYPES:
        return Finding(USE_CODE, LEVEL_NO_SIGNAL, f"CONTRACT_{USE_CODE}_RESIDENTIAL", values=values)
    # 주거 유형과 겹치는 용도(&: 교집합)가 하나라도 있으면 섞임, 하나도 없으면 비주거
    reason = "MIXED" if types & RESIDENTIAL_TYPES else "NON_RESIDENTIAL"
    return Finding(
        USE_CODE,
        LEVEL_CHECK_NEEDED,
        f"CONTRACT_{USE_CODE}_{reason}",
        values=values,
        action_key=USE_ACTION_KEY,
    )


# ---------------------------------------------------------------------------
# 등기부 주소 일치
# ---------------------------------------------------------------------------


def _number(text: str | None) -> int:
    """지번·건물번호 숫자. 부번이 없으면 0."""
    return int(text) if text else 0


def _region(prefix: str) -> tuple[str, tuple[str, ...], str] | None:
    """주소 앞부분의 지역 (시도, 시군구 목록, 나머지 지명). 시도·시군구를 못 찾으면 None.

    prefix: 지번·도로명 바로 앞까지의 글자.
        예: "서울특별시 마포구 서교동" → ("서울", ("마포구",), "서교동")
    등기부에 지번·도로명 주소가 한 줄에 같이 적히면 시도가 여러 번 나온다.
    지번·도로명 바로 앞에 붙은 지역이 그 주소의 지역이라 마지막 시도를 쓴다.
    """
    tokens = prefix.split()
    # 시도가 등장하는 위치 찾기
    sido_at = [i for i, token in enumerate(tokens) if token in _SIDO_BY_NAME]
    if not sido_at:
        return None
    # 마지막 시도 선택 (도로명 주소의 지역 정보를 사용)
    start = sido_at[-1]
    # 나머지
    rest = tokens[start + 1 :]
    # 시군구 추출
    sigungu: list[str] = []
    while rest and _SIGUNGU_PATTERN.fullmatch(rest[0]):
        sigungu.append(rest.pop(0))
    # 시도 이름 정규화
    sido = _SIDO_BY_NAME[tokens[start]]
    # 시군구가 빠지면(OCR 누락 등) 같은 주소도 다르다고 보게 되어 비교하지 않는다
    if not sigungu and sido != SIDO_WITHOUT_SIGUNGU:
        return None
    return sido, tuple(sigungu), "".join(rest)


def _jibun(text: str) -> tuple[object, ...] | None:
    """주소 문장의 첫 지번 (시도, 시군구, 읍면·법정동, 산 여부, 본번, 부번). 없으면 None.

    지역을 읽지 못하면 None이다. 법정동 없이 번호만 비교하면 다른 동의 같은 지번을
    같다고 보게 된다(예: 서교동 123-4와 합정동 123-4).
    """
    match = _JIBUN_PATTERN.search(text)
    if match is None:
        return None
    region = _region(text[: match.end(1)])  # 법정동 이름까지 넣어 읽는다
    if region is None:
        return None
    sido, sigungu, area = region
    is_mountain = match.group(2) is not None
    return sido, sigungu, area, is_mountain, int(match.group(3)), _number(match.group(4))


def _road(text: str) -> tuple[object, ...] | None:
    """주소 문장의 첫 도로명 (시도, 시군구, 도로명, 건물 본번, 부번). 없으면 None.

    도로명은 시군구 안에서만 겹치지 않아 시도·시군구도 같이 비교한다.
    읍·면은 도로명 주소에 빠지기도 해서 비교하지 않는다.
    """
    # 도로명과 건물 번호 추출
    match = _ROAD_PATTERN.search(text)
    if match is None:
        return None
    # 도로명 앞부분에서 시도와 시군구 추출
    region = _region(text[: match.start(1)])
    if region is None:
        return None
    sido, sigungu, _ = region
    road = re.sub(r"\s+", "", match.group(1))
    return sido, sigungu, road, int(match.group(2)), _number(match.group(3))


def _last(pattern: re.Pattern[str], text: str) -> str | None:
    """주소 문장에서 마지막으로 잡힌 값. 동·호는 주소 끝에 오므로 마지막 것을 쓴다."""
    found = pattern.findall(text)
    return found[-1] if found else None


def _compare_address(
    registry_address: str,  # 등기부등본 주소
    *,
    ledger_jibun_address: str | None,  # 건축물대장 지번주소
    address: str | None,  # 사용자 입력 도로명주소
    dong: str | None,
    ho: str | None,
) -> tuple[list[str], list[str]]:
    """등기부등본 주소와 건축물대장 주소가 서로 일치하는지 비교

    둘 다 있는 부분만 비교한다. (비교한 종류, 다른 종류).
    """
    # 비교할 항목을 저장할 리스트(비교 항목, 등기부 값, 입력 값)
    pairs: list[tuple[str, object, object]] = []

    # 동·호는 입력과 등기부 모두 있고, 정규화해서 비어 있지 않을 때만 비교한다
    registry_dong = normalize_dong(_last(_DONG_PATTERN, registry_address))
    if registry_dong and normalize_dong(dong):
        pairs.append((PART_DONG, registry_dong, normalize_dong(dong)))
    registry_ho = normalize_ho(_last(_HO_PATTERN, registry_address))
    if registry_ho and normalize_ho(ho):
        pairs.append((PART_HO, registry_ho, normalize_ho(ho)))

    # 지번은 업로드 주소 코드로 조회한 건축물대장의 대지위치와 비교한다
    registry_jibun, ledger_jibun = _jibun(registry_address), _jibun(ledger_jibun_address or "")
    if registry_jibun and ledger_jibun:
        pairs.append((PART_JIBUN, registry_jibun, ledger_jibun))

    registry_road, input_road = _road(registry_address), _road(address or "")
    if registry_road and input_road:
        pairs.append((PART_ROAD, registry_road, input_road))

    compared = [part for part, _, _ in pairs]
    different = [part for part, left, right in pairs if left != right]
    return compared, different


def judge_address_match(
    registry_fields: list[dict[str, Any]],
    resolved: ResolveResult,
    *,
    address: str | None,
    dong: str | None,
    ho: str | None,
) -> Finding:
    """등기부 주소가 계약할 주소와 같은지 판정한다.

    address: 업로드 표시 주소. 지번은 resolved.building["jibun_address"](대장 대지위치)와 비교한다.
    dong, ho: 업로드 때 사용자가 입력한 값. 등기부에서 채운 값(resolved.ho_input 등)을 넣으면
    등기부를 자기 자신과 비교하게 되므로 넣지 않는다.
    """
    unreadable = Finding(ADDRESS_CODE, LEVEL_UNKNOWN, f"CONTRACT_{ADDRESS_CODE}_UNREADABLE")
    # 등기부등본에서 주소 항목 찾기
    item = next(
        (
            f
            for f in registry_fields
            if isinstance(f, dict) and f.get("key") == REGISTRY_ADDRESS_KEY
        ),
        None,
    )
    # 등기부등본 주소값 추출
    value = item.get("value") if item else None
    if item is None or item.get("status") == FIELD_EMPTY or not isinstance(value, str):
        return unreadable

    # 건축물대장 정보 가져오기
    building = resolved.building or {}
    # 실제 주소 비교 실행
    compared, different = _compare_address(
        value,
        ledger_jibun_address=building.get("jibun_address"),
        address=address,
        dong=dong,
        ho=ho,
    )
    if not compared:
        return unreadable

    values = {"compared": compared, "different": different}
    # 비교 결과가 모두 일치하는 경우
    if not different:
        # 집의 위치를 확인할 수 있는 항목이 비교에 포함되었는지 확인
        # 동·호만 같으면 같은 집인지 알 수 없다. 비교한 내용은 values에 남긴다
        if not LOCATION_PARTS & set(compared):
            return Finding(
                ADDRESS_CODE, LEVEL_UNKNOWN, f"CONTRACT_{ADDRESS_CODE}_UNREADABLE", values=values
            )
        # 위치 정보까지 비교했고 모두 일치한 경우
        return Finding(
            ADDRESS_CODE, LEVEL_NO_SIGNAL, f"CONTRACT_{ADDRESS_CODE}_SAME", values=values
        )

    # 여러 필지에 걸친 건물은 등기부에 다른 필지 지번이 적힐 수 있어 지번만 다르면 확인 필요
    # 대장의 외필지 수나 등기부의 '외 N필지'로 안다. 둘 다 없으면 한 필지로 보고 위험 신호로 둔다
    multi_lot = (building.get("extra_lot_count") or 0) > 0 or bool(_EXTRA_LOT_PATTERN.search(value))
    # 지번만 다른 경우 + 여러 필지인 경우는 무조건 틀린 것이 아니라 추가 확인 필요 안내
    if different == [PART_JIBUN] and multi_lot:
        return Finding(
            ADDRESS_CODE,
            LEVEL_CHECK_NEEDED,
            f"CONTRACT_{ADDRESS_CODE}_MULTI_LOT",
            values=values,
            action_key=MULTI_LOT_ACTION_KEY,
        )
    # 그 외 불일치하는 경우
    return Finding(
        ADDRESS_CODE,
        LEVEL_SIGNAL,
        f"CONTRACT_{ADDRESS_CODE}_DIFFERENT",
        values=values,
        action_key=ADDRESS_ACTION_KEY,
    )


# ---------------------------------------------------------------------------
# 참고 안내
# ---------------------------------------------------------------------------


def building_notes(resolved: ResolveResult) -> list[str]:
    """등급 없는 참고 안내 코드 목록. 건물·호실을 확정하지 못했으면 빈 목록."""
    if resolved.status != STATUS_OK:
        return []
    notes = []
    if OFFICETEL in _use_types(resolved):
        notes.append(NOTE_OFFICETEL)
    # 지하 여부는 집합건물 전유부로 확인한 값만 쓴다
    # 일반건축물은 호실 대장이 없어 계약 공간의 층을 알 수 없으므로 안내하지 않는다
    if resolved.is_collective and (resolved.unit or {}).get("is_basement") is True:
        notes.append(NOTE_BASEMENT)
    if resolved.building_type in MULTI_TENANT_TYPES:
        notes.append(NOTE_MULTI_TENANT)
    return notes


# ---------------------------------------------------------------------------
# 진입점
# ---------------------------------------------------------------------------


def check_building(
    resolved: ResolveResult,
    registry_fields: list[dict[str, Any]],
    *,
    address: str | None,
    dong: str | None,
    ho: str | None,
) -> BuildingChecks:
    """건축물 확인 항목을 판정한다. 예외를 던지지 않고, 판정할 수 없으면 UNKNOWN을 돌려준다.

    resolved: resolve_building() 결과. registry_fields: 사용자가 확인한 등기부 추출값(fields[]).
    나머지는 업로드 입력값이다(judge_address_match 참고).
    """
    findings = (
        judge_building_use(resolved),
        judge_address_match(registry_fields, resolved, address=address, dong=dong, ho=ho),
    )
    return BuildingChecks(findings, tuple(building_notes(resolved)))
