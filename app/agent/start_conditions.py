"""새 대화 시작 카드가 보낸 조건. (Part: 에이전트 / 담당: 소민)

모양은 상태 설계서 3.1절 conditions(camelCase)에서 카드에 있는 항목만 받는다(화면설계서 4.4.2절).
화면에서 온 값은 그대로 state에 저장되므로 여기서 타입과 허용 값을 검사한다. 틀리면 422다.
"""

from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.agent.intent import SEOUL_SIGUNGU_CODES


def _check_sigungu(code: str) -> str:
    if code not in SEOUL_SIGUNGU_CODES.values():
        raise ValueError("서울 시군구 코드가 아닙니다")
    return code


Krw = Annotated[int, Field(ge=0, strict=True)]
SigunguCode = Annotated[str, AfterValidator(_check_sigungu)]
# 허용 값은 housing_recommend_regions 명세 4절과 같다
RentType = Literal["JEONSE", "MONTHLY"]
BuildingType = Literal["APT", "ROW_HOUSE", "OFFICETEL", "DETACHED"]
AreaBand = Literal["UNDER_20", "A20_40", "A40_60", "OVER_60"]


class _CardModel(BaseModel):
    """카드에 없는 항목이 오면 거절한다. 소득·자산을 이 길로 저장하지 않는다."""

    model_config = ConfigDict(alias_generator=to_camel, validate_by_name=True, extra="forbid")


class StartRegion(_CardModel):
    # 고르지 않으면 null이다. 빈 목록은 쓰지 않는다(상태 설계서 3.2절)
    sigungu_codes: list[SigunguCode] | None = Field(default=None, min_length=1)


class StartBudget(_CardModel):
    deposit_max_krw: Krw | None = None
    monthly_rent_max_krw: Krw | None = None
    maintenance_fee_max_krw: Krw | None = None


class StartHousing(_CardModel):
    rent_types: list[RentType] | None = Field(default=None, min_length=1)
    building_types: list[BuildingType] | None = Field(default=None, min_length=1)
    area_bands: list[AreaBand] | None = Field(default=None, min_length=1)


class StartConditions(_CardModel):
    region: StartRegion = Field(default_factory=StartRegion)
    budget: StartBudget = Field(default_factory=StartBudget)
    housing: StartHousing = Field(default_factory=StartHousing)

    def to_paths(self) -> dict[str, Any]:
        """{"budget.depositMaxKrw": 10000000} 모양으로 편다. 보내지 않은 항목은 넣지 않는다.

        null은 남긴다. 미리 채워진 값을 사용자가 지웠다는 뜻이다.
        """
        groups = self.model_dump(by_alias=True, exclude_unset=True)
        return {
            f"{group}.{name}": value
            for group, values in groups.items()
            for name, value in values.items()
        }
