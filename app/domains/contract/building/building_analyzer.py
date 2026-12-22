"""건축물대장에서 매매 시세 조회에 쓸 건물 유형·면적을 정리한다. (ai #84, 담당: 화영)

resolve_building()이 확정한 건물·호실 정보를 받아서
시세 표(sale_transactions)의 건물 유형과 면적으로 바꾼다.

건물 유형 (시세 표는 국토부 실거래 API 4종을 그대로 쓴다)
    아파트                    → APT
    연립주택, 다세대주택      → ROW_HOUSE
    오피스텔                  → OFFICETEL
    단독·다가구·다중주택      → DETACHED
    그 외(근린생활시설 등)    → None (대응 없음)

면적 (시세 표와 같은 기준)
    DETACHED: 표제부 연면적. 시세 표도 건물째 거래라 연면적이다
    나머지:   호실 전용면적

집합건물은 계약하는 호실(전유부)의 용도가 건물과 다르면 호실 용도를 따른다.
주상복합처럼 한 건물에 아파트·오피스텔·상가가 같이 있으면 호실마다 유형이 다르기 때문이다.
유형을 확실히 정할 수 없으면 대응 없음으로 둔다.
잘못된 유형으로 시세를 잡는 것보다 사용자가 넣는 매매가로 넘어가는 편이 낫다.

호출 흐름
    to_sale_target(resolved)           resolve_building() 결과 전체(ResolveResult)
     ├─ _sale_type(resolved)           시세 유형 정하기
     │   └─ _unit_purpose_type(p)      집합건물이면 resolved.unit["purposes"]의 항목 하나씩
     └─ _area(resolved, sale_type)     유형에 맞는 면적(전용면적·연면적) 고르기
"""

from dataclasses import dataclass
from typing import Any

from app.domains.contract.building.building_resolver import (
    APARTMENT,
    BUILDING_TYPE_RULES,
    DETACHED,
    MULTI_FAMILY,
    MULTI_HOUSING,
    MULTIPLEX,
    NON_RESIDENTIAL,
    OFFICETEL,
    ROW_HOUSE,
    STATUS_OK,
    ResolveResult,
)

# 시세 표 building_type 값 (app/domains/housing/README.md)
SALE_APT = "APT"
SALE_ROW_HOUSE = "ROW_HOUSE"
SALE_OFFICETEL = "OFFICETEL"
SALE_DETACHED = "DETACHED"

# resolver 건물 유형 → 시세 표 유형. 여기 없는 유형(비주거·기타)은 대응 없음
# [확인] 다중주택: 단독주택의 한 종류라 DETACHED로 둔다.
#   시세 표(국토부 단독/다가구)에 다중주택 거래가 들어가는지 확인
SALE_TYPE_BY_BUILDING_TYPE = {
    APARTMENT: SALE_APT,  # 아파트 → 아파트
    ROW_HOUSE: SALE_ROW_HOUSE,  # 연립주택 → 연립다세대
    MULTIPLEX: SALE_ROW_HOUSE,  # 다세대주택 → 연립다세대 (국토부는 연립·다세대를 한 종류로 묶음)
    OFFICETEL: SALE_OFFICETEL,  # 오피스텔 → 오피스텔
    DETACHED: SALE_DETACHED,  # 단독주택 → 단독/다가구
    MULTI_FAMILY: SALE_DETACHED,  # 다가구주택 → 단독/다가구
    MULTI_HOUSING: SALE_DETACHED,  # 다중주택 → 단독/다가구 ([확인] 위 주석)
}

# 오피스텔 용도 코드. 전유부 용도 이름이 '업무시설'로만 와도 코드로 오피스텔을 알 수 있다
OFFICETEL_PURPOSE_CODE = "14202"

# 호실 용도에서 종류가 드러나지 않는 이름. 아파트 호실도 '공동주택'으로 올 수 있어
# 이 이름만으로는 정하지 않고 건물 유형을 따른다
GENERIC_PURPOSES = ("공동주택", "도시형생활주택")

# 면적 기준
AREA_EXCLUSIVE = "EXCLUSIVE"  # 호실 전용면적
AREA_TOTAL = "TOTAL"  # 건물 연면적


@dataclass(frozen=True)
class SaleTarget:
    """매매 시세 조회 조건. building_type이 None이면 대응 없음."""

    building_type: str | None = None  # APT / ROW_HOUSE / OFFICETEL / DETACHED
    area: float | None = None  # ㎡. 없으면 시세 산정에서 면적 보정을 하지 않는다
    area_basis: str | None = None  # EXCLUSIVE / TOTAL


def _unit_purpose_type(purpose: dict[str, Any]) -> str | None:
    """호실 용도 항목 하나(resolved.unit["purposes"]의 원소)를 resolver 건물 유형으로 바꾼다.

    None: 정할 수 없음(빈 값, '공동주택' 같은 이름) → 건물 유형을 따른다
    NON_RESIDENTIAL: 주거 유형이 아닌 용도. 규칙에 없는 용도(노유자시설 등)도 여기로 본다
    """

    if purpose.get("code") == OFFICETEL_PURPOSE_CODE:
        return OFFICETEL
    text = f"{purpose.get('name') or ''} {purpose.get('etc') or ''}".strip()
    if not text:
        return None
    for keywords, building_type in BUILDING_TYPE_RULES:
        if any(keyword in text for keyword in keywords):
            if any(keyword in GENERIC_PURPOSES for keyword in keywords):
                return None  # 정하지 못함. _sale_type이 건물 유형(표제부)을 대신 쓴다
            return building_type
    # 규칙에 없는 용도(노유자시설, 숙박시설 등)는 주거로 볼 수 없어 비주거로 본다
    # None과 달리 버려지지 않아서 건물 유형을 따르지 않고 대응 없음이 된다
    return NON_RESIDENTIAL


def _sale_type(resolved: ResolveResult) -> str | None:
    """시세 유형을 정한다. 대응 없음이면 None."""
    # 표제부로 정한 건물 유형(resolver)을 시세 표 유형으로 바꿔 둔다. 예: 아파트 → APT
    # 건물 유형이 없거나 대응표에 없으면(비주거·기타) None
    building_sale_type = SALE_TYPE_BY_BUILDING_TYPE.get(resolved.building_type or "")
    if not (resolved.is_collective and resolved.unit):
        return building_sale_type

    # 집합건물: 호실 용도로 정할 수 있는 것만 모은다
    unit_types = {_unit_purpose_type(p) for p in resolved.unit.get("purposes") or []}
    unit_types.discard(None)
    # 호실 용도로 정한 게 없으면 표제부 건물 유형을 쓴다
    if not unit_types:
        return building_sale_type

    # 한 가지면 그 유형(예: 아파트 건물의 오피스텔 호실, 상가 호실은 대응 없음)
    # 시세 유형이 다른 용도가 섞여 있으면(예: 주거 + 근린생활시설) 대응 없음
    sale_types = {SALE_TYPE_BY_BUILDING_TYPE.get(t or "") for t in unit_types}
    return sale_types.pop() if len(sale_types) == 1 else None


def _area(resolved: ResolveResult, sale_type: str) -> tuple[float | None, str | None]:
    """시세 표와 같은 기준의 면적과 그 기준. 없으면 (None, None)."""
    if sale_type == SALE_DETACHED:
        # 집합건물의 연면적은 건물 전체라 호실 시세에 쓸 수 없다
        # 드물게 집합건물 호실이 단독 유형으로 나오면(호실 용도가 '단독주택' 등)
        # 연면적은 건물 전체라 맞지 않고, 전용면적은 시세 표 기준과 달라 면적을 비운다
        if resolved.is_collective:
            return None, None
        area, basis = (resolved.building or {}).get("total_area"), AREA_TOTAL
    else:
        area, basis = (resolved.unit or {}).get("exclusive_area"), AREA_EXCLUSIVE
    return (area, basis) if area else (None, None)


def to_sale_target(resolved: ResolveResult) -> SaleTarget:
    """resolve_building() 결과로 매매 시세 조회 조건을 만든다.

    건물·호실을 확정하지 못했거나(status가 ok가 아님) 대응하는 유형이 없으면
    빈 SaleTarget(대응 없음)을 돌려준다.
    """
    if resolved.status != STATUS_OK:
        return SaleTarget()

    sale_type = _sale_type(resolved)
    if sale_type is None:
        return SaleTarget()

    area, basis = _area(resolved, sale_type)
    return SaleTarget(sale_type, area, basis)
