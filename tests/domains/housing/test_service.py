"""지역 추천 Tool 흐름 테스트. (ai #41·#42·#43·#70)

DB·Valkey를 부르는 부품(직장 위치, 통근, 추천 데이터 읽기)은 가짜로 바꿔 넣고,
service가 부품을 순서대로 부르고 결과를 ToolResult로 옳게 옮기는지만 본다.
순위 계산 자체는 test_ranking.py, 부품별 DB 읽기는 각 테스트 파일이 확인한다.
"""

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.agent.cards import build_region_card
from app.core.exceptions import BadRequestError
from app.domains.housing import service
from app.domains.housing.models import AreaBand, BuildingType, PriceLevel, RentType
from app.domains.housing.ranking import Candidate, HousingPriority, PriceRow
from app.domains.housing.repository import DongInfo, RateInfo, RecommendInputs
from app.domains.housing.schemas import HousingRecommendRequest, RankingMethod
from app.domains.housing.service import HousingDataUnavailableError, recommend_regions
from app.domains.housing.workplace import WorkLocation, WorkPlaceKind
from app.schemas.tool_result import ToolResultStatus

OFFICETEL, A20_40 = BuildingType.OFFICETEL, AreaBand.A20_40
JEONSE, MONTHLY = RentType.JEONSE, RentType.MONTHLY

# 합성 데이터
DONG_A, DONG_B, GU = "9999010100", "9999010200", "99990"
SCORES = {"SAFETY": 70.0, "CONVENIENCE": 50.0, "PARK": 30.0}


def price(rent_type, deposit, rent=0, level=PriceLevel.DONG):
    return PriceRow(
        building_type=OFFICETEL,
        area_band=A20_40,
        rent_type=rent_type,
        level=level,
        sample_count=12,
        deposit_manwon=deposit,
        rent_manwon=rent,
        p25_deposit_manwon=deposit - 1_000,
        p75_deposit_manwon=deposit + 1_000,
        p25_rent_manwon=rent - 5 if rent else None,
        p75_rent_manwon=rent + 5 if rent else None,
    )


INPUTS = RecommendInputs(
    candidates=[
        Candidate(DONG_A, [price(JEONSE, 15_000), price(MONTHLY, 1_000, 50)], 20, SCORES),
        Candidate(DONG_B, [price(JEONSE, 18_000, level=PriceLevel.GU)], 35, SCORES),
    ],
    dongs={
        DONG_A: DongInfo(DONG_A, GU, "테스트구", "가동"),
        DONG_B: DongInfo(DONG_B, GU, "테스트구", "나동"),
    },
    price_period_end=date(2026, 12, 15),
)
RATE = RateInfo("2026-10", Decimal("3.56"))
WORK = WorkLocation(37.5, 127.0, WorkPlaceKind.STATION, "강남역")


@pytest.fixture
def fake_parts(monkeypatch):
    """DB·Valkey 대신 고정된 값을 돌려준다. calls에 부른 순서를 남긴다."""
    calls = []

    async def find_workplace(conn, text):
        calls.append(("workplace", text))
        return WORK

    async def get_commute_minutes(conn, valkey, lat, lng):
        calls.append(("commute", (lat, lng)))
        return {DONG_A: 20, DONG_B: 35}

    async def load_recommend_inputs(conn, minutes):
        calls.append(("inputs", minutes))
        return INPUTS

    async def load_latest_rate(conn):
        return RATE

    monkeypatch.setattr(service.workplace, "find_workplace", find_workplace)
    monkeypatch.setattr(service.commute, "get_commute_minutes", get_commute_minutes)
    monkeypatch.setattr(service.repository, "load_recommend_inputs", load_recommend_inputs)
    monkeypatch.setattr(service.repository, "load_latest_rate", load_latest_rate)
    return calls


def request(**overrides) -> HousingRecommendRequest:
    fields = {
        "work_address": "강남역",
        "max_commute_minutes": 40,
        "max_deposit_krw": 200_000_000,
        "rent_types": ["JEONSE"],
        "ranking_method": "WEIGHTED",
        "execution_context": {"evaluation_date": "2026-12-27"},
    }
    return HousingRecommendRequest(**(fields | overrides))


async def run(req):
    return await recommend_regions(conn=None, valkey=None, req=req)


# ---------- 흐름 ----------


@pytest.mark.anyio
async def test_parts_are_called_in_order(fake_parts):
    await run(request())

    assert fake_parts == [
        ("workplace", "강남역"),
        ("commute", (37.5, 127.0)),  # 찾은 직장 좌표로 통근을 계산한다
        ("inputs", {DONG_A: 20, DONG_B: 35}),  # 통근 결과를 그대로 넘긴다
    ]


@pytest.mark.anyio
async def test_ok_result(fake_parts):
    result = await run(request())

    assert result.status == ToolResultStatus.OK
    data = result.data
    assert data.method == RankingMethod.WEIGHTED
    assert data.candidate_count == 2
    assert [r.bjd_code for r in data.regions] == [DONG_A, DONG_B]
    first = data.regions[0]
    assert (first.rank, first.sigungu_code, first.sigungu_name, first.dong_name) == (
        1,
        GU,
        "테스트구",
        "가동",
    )
    assert first.commute_minutes == 20
    assert data.work_location.label == "강남역"  # 카드에 "강남역 기준"으로 쓴다
    assert data.relax_suggestions == []


@pytest.mark.anyio
async def test_prices_are_converted_to_krw(fake_parts):
    result = await run(request(rent_types=["JEONSE", "MONTHLY"], max_monthly_rent_krw=600_000))

    jeonse, monthly = result.data.regions[0].market_prices
    assert (jeonse.rent_type, jeonse.deposit_krw, jeonse.monthly_rent_krw) == (
        JEONSE,
        150_000_000,
        None,  # 전세는 월세가 없다
    )
    assert (monthly.deposit_krw, monthly.monthly_rent_krw) == (10_000_000, 500_000)
    assert jeonse.estimate_range is None  # 동 시세면 추정 범위 없음


@pytest.mark.anyio
async def test_gu_price_has_estimate_range(fake_parts):
    result = await run(request())

    [gu_price] = result.data.regions[1].market_prices
    assert gu_price.price_basis == PriceLevel.GU
    assert gu_price.estimate_range.deposit_p25_krw == 170_000_000
    assert gu_price.estimate_range.deposit_p75_krw == 190_000_000
    assert gu_price.estimate_range.monthly_rent_p25_krw is None  # 전세라 월세 범위 없음


@pytest.mark.anyio
async def test_weights_are_decimals(fake_parts):
    result = await run(request(priorities=["COST", "SAFETY", "PARK"]))

    assert result.data.applied_weights == {
        HousingPriority.COST: Decimal("0.5000"),
        HousingPriority.SAFETY: Decimal("0.3333"),
        HousingPriority.PARK: Decimal("0.1667"),
    }


@pytest.mark.anyio
async def test_defaults_are_recorded_in_assumptions(fake_parts):
    result = await run(request())

    assumptions = {a.reason_code: (a.path, a.value) for a in result.assumptions}
    assert assumptions == {
        "HOUSING_DEFAULT_PRIORITIES": ("conditions.preferences", ["COMMUTE", "COST"]),
        "HOUSING_DEFAULT_AREA_BANDS": ("conditions.housing.areaBands", ["UNDER_20", "A20_40"]),
        "HOUSING_DEFAULT_BUILDING_TYPES": (
            "conditions.housing.buildingTypes",
            ["APT", "ROW_HOUSE", "OFFICETEL", "DETACHED"],
        ),
    }


@pytest.mark.anyio
async def test_chosen_values_are_not_assumptions(fake_parts):
    result = await run(
        request(priorities=["COMMUTE"], area_bands=["A20_40"], building_types=["OFFICETEL"])
    )

    assert result.assumptions == []


@pytest.mark.anyio
async def test_versions_and_basis(fake_parts):
    result = await run(request())

    assert result.rule_version == service.RULE_VERSION
    assert result.data_version == "market:2026-12-15|rate:2026-10"
    assert result.basis.evaluation_date == date(2026, 12, 27)
    assert [s.as_of_date for s in result.basis.sources] == [date(2026, 12, 15), date(2026, 10, 1)]


@pytest.mark.anyio
async def test_no_result_has_relax_suggestions(fake_parts):
    # 통근 10분이면 아무 동도 못 지나가고, 통근을 늘리면 나온다
    result = await run(request(max_commute_minutes=10))

    assert result.status == ToolResultStatus.NO_RESULT
    assert result.data.regions == []
    assert result.data.relax_suggestions[0].path == "conditions.commute.maxMinutes"
    assert result.data.relax_suggestions[0].value == 20


@pytest.mark.anyio
async def test_type_advice_is_empty_when_one_rent_type_is_chosen(fake_parts):
    result = await run(request())  # 전세만 골랐다

    advice = result.data.regions[0].type_advice
    assert advice.recommended_type is None
    assert advice.reason_code is None
    assert advice.base_month is None


@pytest.mark.anyio
async def test_type_advice_compares_with_rate_and_shows_rate_month(fake_parts):
    result = await run(request(rent_types=["JEONSE", "MONTHLY"], max_monthly_rent_krw=600_000))

    # 가동: 전세 1억 5,000만, 월세 1,000만/50만 → 600만 ÷ 1억 4,000만 = 4.2857…%
    # 금리 3.56%보다 0.5%p 넘게 높아서 전세 유리
    advice = result.data.regions[0].type_advice
    assert advice.recommended_type == JEONSE
    assert advice.reason_code == "MARKET_JEONSE"
    assert advice.conversion_rate == Decimal("4.29")
    assert advice.base_rate == Decimal("3.56")
    assert advice.base_month == "2026-10"

    # 나동은 전세만 있다 → 비교 없이 "전세만 예산 내", 금리는 붙이지 않는다
    only = result.data.regions[1].type_advice
    assert (only.recommended_type, only.reason_code) == (JEONSE, "ONLY_JEONSE_FITS")
    assert only.conversion_rate is None
    assert only.base_rate is None


@pytest.mark.anyio
async def test_reranked_is_not_supported_yet(fake_parts):
    with pytest.raises(BadRequestError):
        await run(request(ranking_method="RERANKED"))

    assert fake_parts == []  # 아무 부품도 부르지 않는다


@pytest.mark.anyio
async def test_missing_rate_stops(fake_parts, monkeypatch):
    async def no_rate(conn):
        return None

    monkeypatch.setattr(service.repository, "load_latest_rate", no_rate)

    with pytest.raises(HousingDataUnavailableError):
        await run(request())


# ---------- 입력 검사 ----------


def test_monthly_needs_rent_limit():
    with pytest.raises(ValidationError, match="max_monthly_rent_krw"):
        request(rent_types=["MONTHLY"])


@pytest.mark.parametrize(
    "overrides",
    [
        {"max_commute_minutes": 5},  # 10분보다 짧음
        {"max_commute_minutes": 121},  # 120분보다 김
        {"max_deposit_krw": -1},
        {"rent_types": []},
        {"priorities": ["COMMUTE", "COST", "SAFETY", "PARK"]},  # 최대 3개
        {"priorities": ["COST", "COST"]},  # 같은 값 두 번
        {"work_address": ""},
        {"unknown": 1},  # 정해지지 않은 필드
    ],
)
def test_invalid_input(overrides):
    with pytest.raises(ValidationError):
        request(**overrides)


# ---------- Tool 등록 ----------


def test_tool_is_registered():
    from app.tools.base import Domain
    from app.tools.registry import get_tool, list_tools

    tool = get_tool("housing_recommend_regions")

    assert tool in list_tools(Domain.HOUSING)
    # LLM이 보는 인자 설명에 직장 위치를 역·구동으로 받는다는 안내가 들어간다
    assert (
        "지하철역"
        in tool.args_schema.model_json_schema()["properties"]["work_address"]["description"]
    )


# ---------- 조건 변경 재추천 (REQ-026, ai #43) ----------


@pytest.mark.anyio
async def test_same_conditions_give_same_result(fake_parts):
    first = await run(request())
    second = await run(request())
    assert first.model_dump() == second.model_dump()


@pytest.mark.anyio
async def test_tool_does_not_remember_previous_call(fake_parts):
    # Tool은 기억하지 않고 받은 조건 전체로 다시 계산한다.
    # "나머지 조건 유지"는 Agent가 state에서 합쳐서 전체 조건을 다시 보내는 방식으로 한다
    before = await run(request())  # 최대 통근 40분 → 가동(20분)·나동(35분)
    changed = await run(request(max_commute_minutes=30))  # 30분으로 바꾸면 → 가동만
    back = await run(request())  # 다시 40분

    assert [r.dong_name for r in before.data.regions] == ["가동", "나동"]
    assert [r.dong_name for r in changed.data.regions] == ["가동"]
    assert back.model_dump() == before.model_dump()


# ---------- 카드 = Tool 결과 (ai #70, NFR-014) ----------
# 목업이 아니라 service가 만든 진짜 결과로 카드를 만들어 값이 같은지 본다.
# 카드로 나가는 JSON과 같게 model_dump(mode="json")으로 넘긴다.


def _camel(key: str) -> str:
    head, *rest = key.split("_")
    return head + "".join(part.title() for part in rest)


def assert_card_values_come_from_tool(card_value, tool_value, where="props"):
    """카드의 모든 값이 Tool 결과의 같은 이름(snake → camel) 값과 같은지 본다."""
    if isinstance(card_value, dict):
        by_camel = {_camel(k): v for k, v in tool_value.items()}
        for key, value in card_value.items():
            assert key in by_camel, f"{where}.{key}가 Tool 결과에 없다"
            assert_card_values_come_from_tool(value, by_camel[key], f"{where}.{key}")
    elif isinstance(card_value, list):
        assert len(card_value) == len(tool_value), where
        for i, (c, t) in enumerate(zip(card_value, tool_value, strict=True)):
            assert_card_values_come_from_tool(c, t, f"{where}[{i}]")
    else:
        assert card_value == tool_value, where


@pytest.mark.anyio
async def test_card_values_equal_tool_result(fake_parts):
    result = await run(request(rent_types=["JEONSE", "MONTHLY"], max_monthly_rent_krw=600_000))
    dumped = result.model_dump(mode="json")
    card = build_region_card(dumped)
    props, data = card["props"], dumped["data"]

    assert_card_values_come_from_tool(props["regions"], data["regions"], "regions")
    assert_card_values_come_from_tool(props["workLocation"], data["work_location"])
    assert props["evaluationDate"] == dumped["basis"]["evaluation_date"]
    # 전환율 비교(D-27)도 카드에 그대로 나간다
    advice = props["regions"][0]["typeAdvice"]
    assert (advice["conversionRate"], advice["baseRate"], advice["baseMonth"]) == (
        "4.29",
        "3.56",
        "2026-10",
    )
    assert props["workLocation"] == {"kind": "STATION", "label": "강남역"}


@pytest.mark.anyio
async def test_card_leaves_out_internal_values(fake_parts):
    result = await run(request(rent_types=["JEONSE", "MONTHLY"], max_monthly_rent_krw=600_000))
    props = build_region_card(result.model_dump(mode="json"))["props"]

    # 가중치·후보 수 같은 내부 값은 카드로 나가지 않는다 (7절 제외 항목)
    assert set(props) == {"regions", "relaxSuggestions", "workLocation", "evaluationDate"}


@pytest.mark.anyio
async def test_card_fallback_text_with_results(fake_parts):
    result = await run(request(rent_types=["JEONSE", "MONTHLY"], max_monthly_rent_krw=600_000))
    card = build_region_card(result.model_dump(mode="json"))

    # 나동은 강점이 없어 "강점"을 빼고, 전세만 있어 "전세만 예산 내"를 붙인다
    assert card["fallbackText"] == (
        "추천 동네 2곳: 1. 테스트구 가동(예상 통근 20분, 강점 통근·비용, 전세 유리) / "
        "2. 테스트구 나동(예상 통근 35분, 전세만 예산 내)"
    )


@pytest.mark.anyio
async def test_card_for_no_result_has_relax_suggestions(fake_parts):
    # 통근 10분이면 0곳. 예전에는 regions[0]을 읽다가 카드 만들기가 실패했다
    result = await run(request(max_commute_minutes=10))
    dumped = result.model_dump(mode="json")
    card = build_region_card(dumped)

    assert card["props"]["regions"] == []
    assert card["props"]["relaxSuggestions"][0] == {
        "path": "conditions.commute.maxMinutes",
        "value": 20,
        "regionCount": 1,
    }
    assert card["fallbackText"].startswith(
        "조건에 맞는 동네가 없어요. 바꿔 볼 조건: 최대 통근 20분이면 1곳"
    )
