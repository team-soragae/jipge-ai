"""주소 + 동/호 입력으로 분석 대상 건물·호실을 확정하고 위험분석용 건축물대장 데이터를 정리한다.

(ai #83, 담당: 화영)

흐름
    1. 표제부 조회
    2. 대상 건물 확정 (부속건물 제외, 건물이 여러 개면 입력한 동으로 확정)
    3. 건물 유형 판별 (조회 흐름을 정하기 위한 것: 집합건물이면 호실 확정)
    4. 집합건물이면 입력한 호수로 호실 확정
    5. 유형별로 필요한 대장만 추가 조회해서 분석용 데이터 정리

동/호 처리 원칙
    - 동과 호는 입력칸을 나눠서 따로 받는다
    - 정규화한 값이 대장과 일치하는 건물/호실이 정확히 하나면 진행, 아니면 중단한다
      (되묻기·추천·선택 없음)
"""

import re
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

from app.domains.contract.building.address_api import AddressInfo
from app.domains.contract.building.address_normalizer import normalize_dong, normalize_ho
from app.domains.contract.building.building_ledger import (
    TIMEOUT_SEC,
    BuildingLedgerAPIError,
    IncompleteResultError,
    error_detail,
    fetch_building_ledger,
)

# 건축물대장 오퍼레이션 호출 함수
LedgerFetcher = Callable[..., Awaitable[list[dict[str, Any]]]]

# ---------------------------------------------------------------------------
# 상수
# ---------------------------------------------------------------------------

STATUS_OK = "ok"
STATUS_NOT_MATCHED = "not_matched"
STATUS_LEDGER_NOT_FOUND = "ledger_not_found"
STATUS_ERROR = "error"
STATUS_UNSUPPORTED = "unsupported"

# not_matched 이유
REASON_BUILDING_NOT_FOUND = (
    "building_not_found"  # 표제부는 있지만 주건축물이 없음 (부속건축물만 있음)
)
REASON_DONG_REQUIRED = "dong_required"  # 건물이 여러 개인데 동 입력이 없음
REASON_DONG_NOT_FOUND = "dong_not_found"  # 입력한 동이 대장에 없음
REASON_DONG_AMBIGUOUS = "dong_ambiguous"  # 입력한 동과 일치하는 건물이 여러 개
REASON_HO_REQUIRED = "ho_required"  # 집합건물인데 호 입력이 없음
REASON_HO_NOT_FOUND = "ho_not_found"  # 입력한 호수가 대장에 없음
REASON_HO_AMBIGUOUS = "ho_ambiguous"  # 같은 호수 이름이 여러 개 등록돼 있음
REASON_NO_UNIT_LEDGER = "no_unit_ledger"  # 집합건물인데 전유부(호실별 대장)가 없음

# 동 확인 결과
DONG_MATCHED = "matched"  # 입력한 동이 대장 동 이름과 일치
DONG_NOT_GIVEN = "not_given"  # 동 입력 없음 (건물이 하나라 필요 없음)
DONG_NOT_VERIFIED = "not_verified"  # 동을 입력했지만 대장에 실제 동 이름이 없어 확인 못 함

# 호 확인 결과
HO_MATCHED = "matched"  # 입력한 호수가 대장 전유부와 일치 (집합건물)
HO_NOT_GIVEN = "not_given"  # 호 입력 없음 (일반건축물이라 필요 없음)
HO_NOT_APPLICABLE = "not_applicable"  # 호수를 입력했지만 일반건축물이라 대장으로 확인할 수 없음

# 건물 유형
DETACHED = "단독주택"
MULTI_FAMILY = "다가구주택"
MULTI_HOUSING = "다중주택"
APARTMENT = "아파트"
MULTIPLEX = "다세대주택"
ROW_HOUSE = "연립주택"
OFFICETEL = "오피스텔"
NON_RESIDENTIAL = "비주거(근린생활시설 등)"
OTHER = "기타"

# 용도 이름 → 건물 유형 판별 규칙. (찾을 단어들, 건물 유형)
# 주용도 이름 + 기타용도 글자에 단어가 들어 있으면 그 유형으로 본다
# 위에서부터 차례로 보고 처음 걸린 줄을 쓰므로 순서가 중요하다
BUILDING_TYPE_RULES: list[tuple[tuple[str, ...], str]] = [
    # '공동주택(아파트)'처럼 넓은 이름과 같이 와도 구체적인 이름을 먼저 잡는다
    (("아파트",), APARTMENT),
    # '업무시설(오피스텔)'이 아래 '업무'(비주거)에 걸리기 전에 잡는다
    (("오피스텔",), OFFICETEL),
    (("다세대",), MULTIPLEX),
    (("연립",), ROW_HOUSE),
    # '단독주택(다가구주택)'처럼 와도 다가구로 잡히게 '단독'보다 먼저 본다
    (("다가구",), MULTI_FAMILY),
    (("다중주택",), MULTI_HOUSING),
    (("단독",), DETACHED),
    # 종류가 드러나지 않는 공동주택은 다세대로 본다 (호실 용도에서는 따로 처리: building_analyzer)
    (("공동주택", "도시형생활주택"), MULTIPLEX),
    # 주거가 아닌 대표 용도. 여기에도 없으면 resolver는 기타(OTHER)로 본다
    (("근린생활", "업무", "판매"), NON_RESIDENTIAL),
]

# 전유부 페이지 상한 (100건 x 50페이지 = 5,000호실)
EXPOS_MAX_PAGES = 50

_DEFAULT_DONG_PATTERN = re.compile(r"주건축물제?\d+동")


# ---------------------------------------------------------------------------
# 결과 객체
# ---------------------------------------------------------------------------


@dataclass
class ResolveResult:
    """건물 및 호실 정보 조회 결과"""

    status: str
    message: str = ""
    reason: str | None = None
    building_type: str | None = None
    is_collective: bool | None = None  # 집합건물 여부
    building: dict[str, Any] | None = None  # 대상 건물 데이터
    unit: dict[str, Any] | None = None  # 대상 호실 데이터 (집합건물)
    dong_check: str | None = None
    ho_check: str | None = None
    dong_input: str | None = None  # 사용자가 입력한 동 (분석 안내 문구 및 디버깅용)
    ho_input: str | None = None
    missing: list[str] = field(default_factory=list)  # 조회에 실패해서 빠진 항목
    raw: dict[str, Any] = field(default_factory=dict)  # 원본 응답 (디버깅용)

    # ResolveResult 객체 -> 딕셔너리
    def to_dict(self, *, include_raw: bool = False) -> dict[str, Any]:
        d = asdict(self)
        if not include_raw:  # 원본 데이터 포함하지 않을 경우
            d.pop("raw")  # raw 키 제거
        return d


# ---------------------------------------------------------------------------
# 값 변환
# ---------------------------------------------------------------------------


def _to_float(value: Any) -> float | None:
    """숫자 또는 숫자 문자열을 실수로 변환"""
    if isinstance(value, str):
        value = value.replace(",", "").strip()
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    number = _to_float(value)
    return int(number) if number is not None else None


def _text(value: Any) -> str:
    """API 빈 값을 ''로 처리"""
    return str(value).strip() if value is not None else ""


def _clean_input(value: Any) -> str | None:
    """사용자 입력값 정리(빈 값은 None)"""
    return _text(value) or None


# ---------------------------------------------------------------------------
# 대장 항목 판단
# ---------------------------------------------------------------------------


def _is_default_dong_name(name: str | None) -> bool:
    """대장에 동이 없는 건물에 들어가는 기본 동 이름인지 구분한다.

    '주건축물제1동' -> True, 그 외 -> False
    """
    return _DEFAULT_DONG_PATTERN.fullmatch(re.sub(r"\s+", "", str(name or ""))) is not None


def _find_units(ho_input: str | None, units: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """입력한 호수와 이름이 같은 호실 목록. 결과가 1개일 때만 분석을 진행한다."""
    target = normalize_ho(ho_input)
    if not target:
        return []
    return [u for u in units if normalize_ho(u.get("hoNm")) == target]


def is_basement(item: dict[str, Any]) -> bool | None:
    """건축물대장 정보로 지하 여부를 판단한다. 판단할 수 없으면 None."""
    code = _text(item.get("flrGbCd"))
    name = _text(item.get("flrGbCdNm"))

    if code == "10":
        return True
    if code in ("20", "30"):
        return False
    if name == "지하":
        return True
    if name in ("지상", "옥탑"):
        return False
    return None


def floor_no(item: dict[str, Any]) -> int | None:
    """대장 층 번호. 숫자가 아니면 None."""
    text = _text(item.get("flrNo"))
    return int(text) if text.isdigit() else None


def _is_main_building(item: dict[str, Any]) -> bool:
    """주건축물 여부(mainAtchGbCd: 0 주건축물, 1 부속건축물).

    코드가 비어 있으면 이름으로 확인하고, 둘 다 불명확하면 주건축물 후보로 포함한다.
    """
    code = _text(item.get("mainAtchGbCd"))
    if code in ("0", "1"):
        return code == "0"
    return "부속" not in _text(item.get("mainAtchGbCdNm"))


def _same_building(item: dict[str, Any], target_title: dict[str, Any]) -> bool:
    """층별개요 항목이 대상 건물의 것인지 확인한다(관리번호 -> 동 이름 순으로 비교)."""
    pk_item, pk_target = _text(item.get("mgmBldrgstPk")), _text(target_title.get("mgmBldrgstPk"))
    if pk_item and pk_target:
        return pk_item == pk_target
    return normalize_dong(item.get("dongNm")) == normalize_dong(target_title.get("dongNm"))


def _same_unit(item: dict[str, Any], unit_item: dict[str, Any]) -> bool:
    """항목이 확정된 대상 호실의 것인지 확인한다(관리번호 -> 동·호 이름 순으로 비교)."""
    pk_item, pk_unit = _text(item.get("mgmBldrgstPk")), _text(unit_item.get("mgmBldrgstPk"))
    if pk_item and pk_unit:
        return pk_item == pk_unit
    return normalize_dong(item.get("dongNm")) == normalize_dong(
        unit_item.get("dongNm")
    ) and normalize_ho(item.get("hoNm")) == normalize_ho(unit_item.get("hoNm"))


def _purpose(item: dict[str, Any]) -> dict[str, str]:
    """용도 정보"""
    return {
        "code": _text(item.get("mainPurpsCd")),
        "name": _text(item.get("mainPurpsCdNm")),
        "etc": _text(item.get("etcPurps")),
    }


def _is_collective(title: dict[str, Any]) -> bool | None:
    """집합건물 여부. 판단할 수 없으면 None."""
    code = _text(title.get("regstrGbCd"))
    if code == "1":
        return False
    if code == "2":
        return True

    name = _text(title.get("regstrGbCdNm"))
    if "집합" in name:
        return True
    if "일반" in name:
        return False
    return None


def classify_building(title: dict[str, Any]) -> tuple[str, bool | None]:
    """건물 유형과 집합건물 여부를 판별한다(집합건물이면 호실 확정 흐름으로 간다)."""
    purpose = f"{_text(title.get('mainPurpsCdNm'))} {_text(title.get('etcPurps'))}"
    building_type = next(
        (
            result
            for keywords, result in BUILDING_TYPE_RULES
            if any(keyword in purpose for keyword in keywords)
        ),
        OTHER,
    )
    return building_type, _is_collective(title)


# ---------------------------------------------------------------------------
# 대상 확정
# ---------------------------------------------------------------------------


def _not_matched(result: ResolveResult, reason: str, message: str) -> None:
    result.status = STATUS_NOT_MATCHED
    result.reason = reason
    result.message = message


def _select_building(
    result: ResolveResult, titles: list[dict[str, Any]], dong_input: str | None
) -> dict[str, Any] | None:
    """표제부 목록에서 대상 건물 1개를 확정한다."""
    # 부속건축물(창고 등)은 계약 대상 건물로 확정하지 않는다
    main_titles = [t for t in titles if _is_main_building(t)]

    if not main_titles:
        _not_matched(
            result, REASON_BUILDING_NOT_FOUND, "해당 주소에서 주건축물을 확인하지 못했어요."
        )
        return None

    if len(main_titles) == 1:
        only = main_titles[0]
        ledger_dong = _text(only.get("dongNm"))
        if not dong_input:
            result.dong_check = DONG_NOT_GIVEN
            return only
        # 대장 동 이름이 없거나, 기본값인 경우
        if not ledger_dong or _is_default_dong_name(ledger_dong):
            result.dong_check = DONG_NOT_VERIFIED
            return only
        if normalize_dong(dong_input) == normalize_dong(ledger_dong):
            result.dong_check = DONG_MATCHED
            return only
        _not_matched(
            result, REASON_DONG_NOT_FOUND, f"'{dong_input}'을(를) 건축물대장에서 찾을 수 없습니다."
        )
        return None

    if not dong_input:
        _not_matched(
            result, REASON_DONG_REQUIRED, "같은 지번에 건물이 여러 동 있어요. 동을 입력해 주세요."
        )
        return None

    target = normalize_dong(dong_input)
    # 입력한 동과 일치하는 데이터 찾기
    matched = [t for t in main_titles if normalize_dong(t.get("dongNm")) == target]

    if len(matched) == 1:
        result.dong_check = DONG_MATCHED
        return matched[0]
    if len(matched) > 1:
        _not_matched(
            result,
            REASON_DONG_AMBIGUOUS,
            f"'{dong_input}'에 해당하는 건물이 여러 개 있어 분석 대상을 확정할 수 없어요.",
        )
        return None

    _not_matched(
        result, REASON_DONG_NOT_FOUND, f"'{dong_input}'을(를) 건축물대장에서 찾을 수 없습니다."
    )
    return None


async def _select_unit(
    result: ResolveResult,
    fetch: LedgerFetcher,
    target_title: dict[str, Any],
    ho_input: str | None,
) -> dict[str, Any] | None:
    """집합건물에서 전유부 목록을 조회해 입력한 호수와 일치하는 호실 1개를 확정한다."""
    if not ho_input:
        _not_matched(result, REASON_HO_REQUIRED, "호수를 입력해 주세요.")
        return None

    target_dong = _text(target_title.get("dongNm"))
    # 기본 동 이름('주건축물제1동')은 실제 동이 아니라서 전유부를 동으로 거르지 않는다
    if _is_default_dong_name(target_dong):
        target_dong = ""

    try:
        # 전유부 조회
        expos = await fetch(
            "expos", extra_params={"dongNm": target_dong}, max_pages=EXPOS_MAX_PAGES
        )
    except IncompleteResultError as e:
        # 입력이 틀린 게 아니라 대상 확정에 필요한 데이터를 다 받지 못한 경우
        result.raw["expos_error"] = error_detail(e)
        result.status = STATUS_ERROR
        result.message = "호실 목록을 모두 조회하지 못해 분석 대상을 확정할 수 없습니다."
        return None
    except BuildingLedgerAPIError as e:
        result.raw["expos_error"] = error_detail(e)
        result.status = STATUS_ERROR
        result.message = "호실 정보(전유부) 조회에 실패했어요. 잠시 후 다시 시도해 주세요."
        return None

    # dongNm 파라미터가 반영되지 않는 경우에 대비해 한 번 더 동으로 거른다
    if target_dong:
        expos = [e for e in expos if normalize_dong(e.get("dongNm")) == normalize_dong(target_dong)]
    result.raw["expos_count"] = len(expos)

    matched = _find_units(ho_input, expos)  # 입력한 호수와 이름이 같은 호실 목록
    if not matched:
        if not expos:
            _not_matched(
                result,
                REASON_NO_UNIT_LEDGER,
                "이 건물의 호실별 건축물대장(전유부)을 찾을 수 없습니다.",
            )
        else:
            _not_matched(
                result, REASON_HO_NOT_FOUND, f"'{ho_input}'을(를) 건축물대장에서 찾을 수 없습니다."
            )
        return None
    if len(matched) > 1:
        _not_matched(
            result,
            REASON_HO_AMBIGUOUS,
            f"건축물대장에 '{ho_input}'(으)로 등록된 호실이 여러 개라 확정할 수 없습니다.",
        )
        return None
    return matched[0]


# ---------------------------------------------------------------------------
# 데이터 정리
# ---------------------------------------------------------------------------


def _building_summary(title: dict[str, Any]) -> dict[str, Any]:
    return {
        "mgm_bldrgst_pk": _text(title.get("mgmBldrgstPk")),
        "name": _text(title.get("bldNm")),
        "dong": _text(title.get("dongNm")),
        "address": _text(title.get("newPlatPlc")) or _text(title.get("platPlc")),
        # 대지위치(지번 주소). 등기부 지번과 법정동까지 비교할 때 쓴다(building_checks)
        "jibun_address": _text(title.get("platPlc")),
        "register_type": _text(title.get("regstrGbCdNm")),  # 일반 / 집합
        "purpose": _purpose(title),  # 주용도 코드·이름·기타용도
        "structure": _text(title.get("strctCdNm")),
        "use_approval_date": _text(title.get("useAprDay")),  # 사용승인일 (YYYYMMDD)
        "ground_floors": _to_int(title.get("grndFlrCnt")),
        "underground_floors": _to_int(title.get("ugrndFlrCnt")),
        "total_area": _to_float(title.get("totArea")),
        "households": _to_int(title.get("hhldCnt")),  # 세대수
        "families": _to_int(title.get("fmlyCnt")),  # 가구수
        "ho_count": _to_int(title.get("hoCnt")),
        "extra_lot_count": _to_int(title.get("bylotCnt")),  # 외필지 수 (대표 지번 외 필지 수)
    }


async def _collect_general(
    result: ResolveResult, fetch: LedgerFetcher, target_title: dict[str, Any]
) -> None:
    """일반건축물(다가구, 단독 등): 건물 전체 기준 데이터"""
    building = result.building  # 대상 건물 데이터
    if building is None:
        return

    # 층별개요: 각 층의 용도 구성 (계약 공간의 용도를 판정하는 근거로 쓰지 않음)
    try:
        floors = [f for f in await fetch("floor") if _same_building(f, target_title)]
    except BuildingLedgerAPIError as e:
        result.missing.append("floor")
        result.raw["floor_error"] = error_detail(e)
        return

    building["floors"] = [
        {
            "floor": _text(f.get("flrNoNm"))
            or f"{_text(f.get('flrGbCdNm'))} {_text(f.get('flrNo'))}",
            "is_basement": is_basement(f),
            "purpose": _purpose(f),
            "area": _to_float(f.get("area")),
        }
        for f in floors
    ]
    result.raw["floors"] = floors


async def _collect_unit(
    result: ResolveResult, fetch: LedgerFetcher, unit_item: dict[str, Any]
) -> None:
    """집합건물: 확정한 호실의 상세 정보 정리"""
    dong, ho = _text(unit_item.get("dongNm")), _text(unit_item.get("hoNm"))
    unit: dict[str, Any] = {
        "dong": dong,
        "ho": ho,
        "floor_type": _text(unit_item.get("flrGbCdNm")),
        "floor_no": floor_no(unit_item),
        "is_basement": is_basement(unit_item),
        "purposes": [],  # 전유 부분의 용도 (여러 건이면 전부)
        "exclusive_area": None,
        "common_area": None,
    }
    result.unit = unit

    try:
        # 전유공용면적 API가 돌려준 면적 항목 목록
        areas = await fetch("expos_pubuse_area", extra_params={"dongNm": dong, "hoNm": ho})
    except BuildingLedgerAPIError as e:
        result.missing.append("expos_pubuse_area")
        result.raw["expos_pubuse_area_error"] = error_detail(e)
        return

    # 전유공용면적 API는 호실 하나를 전유·공용 부분으로 나눠 주므로 대상 호실 것만 남긴다
    areas = [a for a in areas if _same_unit(a, unit_item)]
    exclusive = [a for a in areas if _text(a.get("exposPubuseGbCd")) == "1"]  # 1: 전유
    common = [a for a in areas if _text(a.get("exposPubuseGbCd")) == "2"]  # 2: 공용
    # 전유·공용 면적 합계(㎡). 대장 면적은 소수 셋째 자리 이상까지 와서
    # 합산 오차만 정리하려고 넷째 자리에서 반올림. 합이 0이면 None
    unit["exclusive_area"] = round(sum(_to_float(a.get("area")) or 0 for a in exclusive), 4) or None
    unit["common_area"] = round(sum(_to_float(a.get("area")) or 0 for a in common), 4) or None
    # 호실의 전유 부분을 용도별로 정리한 목록
    unit["purposes"] = [dict(_purpose(a), area=_to_float(a.get("area"))) for a in exclusive]
    result.raw["expos_pubuse_area"] = areas


# ---------------------------------------------------------------------------
# 진입점
# ---------------------------------------------------------------------------


async def resolve_building(
    address: AddressInfo,  # 추출된 주소 정보
    *,
    dong: str | None = None,
    ho: str | None = None,
    registry: dict[str, Any] | None = None,
    supported_types: set[str] | None = None,
    fetcher: LedgerFetcher = fetch_building_ledger,
) -> ResolveResult:
    """주소로 분석 대상 건물(과 호실)을 확정하고 건축물대장 데이터를 정리해서 돌려준다.

    dong, ho: 사용자가 입력한 동·호. 없으면 registry(등기부 추출 결과)의 값을 쓴다.
    supported_types: 지원할 건물 유형 집합 (None이면 전부 지원)
    입력한 동/호로 대상을 확정하지 못하면 status="not_matched"로 중단하고 reason에 이유를 담는다.
    """
    registry = registry or {}
    dong_input = _clean_input(dong) or _clean_input(registry.get("dong"))
    ho_input = _clean_input(ho) or _clean_input(registry.get("ho"))
    if dong_input and not normalize_dong(dong_input):  # '동'만 입력한 경우
        dong_input = None
    if ho_input and not normalize_ho(ho_input):  # '호'만 입력한 경우
        ho_input = None

    result = ResolveResult(status=STATUS_OK, dong_input=dong_input, ho_input=ho_input)

    # 같은 서버에 여러 번 요청하므로 클라이언트 하나로 연결을 재사용한다
    async with httpx.AsyncClient(timeout=TIMEOUT_SEC) as client:

        async def fetch(key: str, **kwargs: Any) -> list[dict[str, Any]]:
            return await fetcher(key, address, client=client, **kwargs)

        # 1. 표제부 조회
        try:
            titles = await fetch("title")
        except BuildingLedgerAPIError as e:
            result.status = STATUS_ERROR
            result.message = "건축물대장 조회에 실패했어요. 잠시 후 다시 시도해 주세요."
            result.raw["title_error"] = error_detail(e)
            return result
        result.raw["title"] = titles

        if not titles:
            result.status = STATUS_LEDGER_NOT_FOUND
            result.message = (
                "입력한 주소로 건축물대장을 조회하지 못했습니다. "
                "주소와 건축물 정보를 다시 확인하거나 "
                "관련 기관을 통해 건축물 등록 여부를 확인해 주세요."
            )
            return result

        # 2. 대상 건물 확정
        # 분석 대상으로 확정한 건물의 표제부 한 건
        target = _select_building(result, titles, dong_input)
        if target is None:
            return result

        # 3. 건물 유형 판별
        result.building_type, result.is_collective = classify_building(target)
        result.building = _building_summary(target)

        # 집합/일반을 모르면 호실을 확정할지 정할 수 없다
        # 일반건축물로 넘어가면 집합건물 호실을 건물 전체 기준으로 잘못 분석하므로 중단한다
        if result.is_collective is None:
            result.status = STATUS_UNSUPPORTED
            result.message = (
                "건축물대장의 일반/집합 구분을 확인할 수 없어 분석 대상을 확정하지 못했어요."
            )
            return result

        # 지원할 건물 유형 집합 체크
        if supported_types is not None and result.building_type not in supported_types:
            result.status = STATUS_UNSUPPORTED
            result.message = f"{result.building_type}은(는) 아직 지원하지 않는 유형이에요."
            return result

        # 4. 유형별 데이터 수집
        if result.is_collective:
            # 전유부에서 찾은 호실 한 건
            unit_item = await _select_unit(result, fetch, target, ho_input)
            if unit_item is None:
                return result
            result.ho_check = HO_MATCHED
            await _collect_unit(result, fetch, unit_item)  # 호실 상세 정리
        else:
            # 일반건축물은 전유부가 없어 입력한 호수를 대장으로 확인할 수 없다
            # 호수를 입력했으면 건물 전체 기준으로 분석했다고 안내하기 위해 표시한다
            result.ho_check = HO_NOT_APPLICABLE if ho_input else HO_NOT_GIVEN
            await _collect_general(result, fetch, target)

        result.message = "분석 대상을 확정했어요."
        return result
