"""지역 추천 Tool 입출력 스키마. (ai #41, 담당: 혜빈)

기준: docs/tools/housing_recommend_regions.md 4절(입력)·6절(출력),
공통 계약 docs/tools/common-contract.md.
- 금액은 모두 원(KRW) 단위 정수다. DB 시세(만원)는 service가 원으로 바꿔 넣는다
- 필드 이름은 Tool 내부 모델이라 snake_case다(공통 계약 5.2)
- 입력 모델은 그대로 LLM Tool 인자 스키마가 되므로 Field description이 LLM에 전달된다
"""

from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domains.housing.models import AreaBand, BuildingType, PriceLevel, RentType
from app.domains.housing.ranking import HousingPriority
from app.domains.housing.workplace import WorkPlaceKind
from app.schemas.tool_result import ToolResult


class RankingMethod(StrEnum):
    """순위 방식. 실험·채택 설정이라 Runtime(소민)이 정해 넣는다(Tool 명세 3절)."""

    WEIGHTED = "WEIGHTED"  # 규칙 기반 가중합
    RERANKED = "RERANKED"  # 규칙 후보를 LLM이 다시 정렬 (REQ-031, 아직 지원하지 않음)


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# 입력 (Tool 명세 4절)
# ---------------------------------------------------------------------------


class ExecutionContext(_Input):
    """Runtime이 넣는 실행 기준(공통 계약 5절). LLM이 만들지 않는다."""

    evaluation_date: date = Field(description="추천 기준일")
    rule_version: str | None = Field(default=None, description="null이면 최신 규칙")
    data_version: str | None = Field(default=None, description="null이면 최신 데이터")


class HousingRecommendRequest(_Input):
    work_address: str = Field(
        min_length=1,
        max_length=100,
        description=(
            "직장 위치. 서울 지하철역 이름(예: 강남역) 또는 동 이름(예: 역삼동, 강남구 역삼동). "
            "구만으로는 찾지 못한다. "
            "상세 주소나 버스 정류장 이름은 받지 않는다"
        ),
    )
    max_commute_minutes: int = Field(ge=10, le=120, description="최대 통근 시간(분)")
    max_deposit_krw: int = Field(ge=0, description="보증금 상한(원)")
    max_monthly_rent_krw: int | None = Field(
        default=None, ge=0, description="월세 상한(원, 관리비 제외). 월세를 고르면 필수"
    )
    rent_types: list[RentType] = Field(
        min_length=1, max_length=2, description="거래 유형. JEONSE, MONTHLY 중 1개 이상"
    )
    priorities: list[HousingPriority] = Field(
        default_factory=list,
        max_length=3,
        description="선호 조건. 앞에 있을수록 중요하다. 비우면 [COMMUTE, COST]",
    )
    building_types: list[BuildingType] | None = Field(
        default=None, min_length=1, description="주택 유형. null이면 4종 전체"
    )
    area_bands: list[AreaBand] | None = Field(
        default=None, min_length=1, description="전용면적 구간. null이면 [UNDER_20, A20_40]"
    )
    ranking_method: RankingMethod = Field(description="순위 방식 (서버가 정한다)")
    execution_context: ExecutionContext

    @model_validator(mode="after")
    def _check_combination(self) -> "HousingRecommendRequest":
        # 목록에 같은 값이 두 번 있으면 우선순위·조합 계산이 어긋나서 막는다
        for name in ("rent_types", "priorities", "building_types", "area_bands"):
            values = getattr(self, name) or []
            if len(set(values)) != len(values):
                raise ValueError(f"{name}에 같은 값이 두 번 있습니다.")
        if RentType.MONTHLY in self.rent_types and self.max_monthly_rent_krw is None:
            raise ValueError("월세를 고르면 max_monthly_rent_krw가 필요합니다.")
        return self


# ---------------------------------------------------------------------------
# 출력 (Tool 명세 6절)
# ---------------------------------------------------------------------------


class EstimateRange(_Out):
    """구 추정(GU) 시세의 25~75 백분위(원). 카드에 "추정 범위"로 보여 준다(REQ-027)."""

    deposit_p25_krw: int | None
    deposit_p75_krw: int | None
    monthly_rent_p25_krw: int | None  # 전세면 null
    monthly_rent_p75_krw: int | None


class MarketPrice(_Out):
    """거래 유형마다 대표 조합 1개의 시세 (설계서 5.5)."""

    rent_type: RentType
    building_type: BuildingType
    area_band: AreaBand
    deposit_krw: int  # 보증금 중앙값(원)
    monthly_rent_krw: int | None  # 월세 중앙값(원). 전세면 null
    price_basis: PriceLevel  # DONG(동 거래 5건 이상), GU(구 추정)
    sample_count: int
    estimate_range: EstimateRange | None  # GU일 때만


class TypeAdvice(_Out):
    """전세·월세 추천 (설계서 6). 거래 유형을 하나만 골랐으면 모두 null.

    conversion_rate·base_rate·base_month는 실제로 비교했을 때(MARKET_*, SIMILAR)만 채운다.
    """

    recommended_type: RentType | None = None
    reason_code: str | None = None
    conversion_rate: Decimal | None = None
    base_rate: Decimal | None = None
    base_month: str | None = None


class RegionRecommendation(_Out):
    rank: int = Field(ge=1, le=5)
    bjd_code: str  # 법정동 코드 10자리
    sigungu_code: str  # 구 코드 5자리. 공고 연결(REQ-028)에 쓴다
    sigungu_name: str
    dong_name: str
    commute_minutes: int  # 예상 통근 시간(분)
    market_prices: list[MarketPrice]
    type_advice: TypeAdvice
    strength_factors: list[HousingPriority]  # 추천 이유, 최대 2개


class RelaxSuggestion(_Out):
    path: str  # 바꿀 state 경로
    value: int | list[str]  # 바꿀 값. 제안 버튼은 path·value로 conditions.update payload를 만든다
    region_count: int  # 이 값이면 추천되는 동 수


class WorkLocation(_Out):
    """통근 계산 기준. 카드에 "강남역 기준"처럼 보여 준다(12/27 결정).

    사용자가 말한 원문이 아니라 우리가 찾은 역·동 이름이다. 상세 주소는 담지 않는다.
    """

    kind: WorkPlaceKind  # STATION(역 위치) 또는 DONG(동 중심)
    label: str  # 예: "강남역", "강남구 역삼동"


class HousingRecommendData(_Out):
    method: RankingMethod
    candidate_count: int  # 예산·통근 필터를 통과한 동 수
    applied_weights: dict[HousingPriority, Decimal]  # 실제 가중치(합 1)
    missing_factors: list[HousingPriority]  # 점수가 없어 뺀 요소
    work_location: WorkLocation
    regions: list[RegionRecommendation]  # 최대 5개, 순위순
    relax_suggestions: list[RelaxSuggestion]  # 결과 없음일 때만, 최대 3개


HousingRecommendResult = ToolResult[HousingRecommendData]
