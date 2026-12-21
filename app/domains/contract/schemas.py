"""계약 서류 OCR · 위험 분석 입출력 스키마. (담당: 화영)"""

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class _CamelModel(BaseModel):
    """JSON은 camelCase, Python 필드는 snake_case로 쓴다."""

    # validate_by_name: 파이썬 코드에서 snake_case 이름으로 값을 넣어도 받아 준다
    model_config = ConfigDict(alias_generator=to_camel, validate_by_name=True)


class AddressCandidate(_CamelModel):
    """주소 검색 후보 하나. 화면에 보여 주고, 사용자가 고르면 코드 값을 업로드 요청에 넣는다."""

    road_address: str = Field(description="도로명주소 (표시용)")
    jibun_address: str = Field(description="지번주소 (표시용)")
    building_name: str = Field(description="건물 이름 (표시용). 없으면 빈 문자열")
    zip_code: str = Field(description="우편번호 (표시용)")
    adm_cd: str = Field(description="법정동코드 10자리 (업로드 요청용)")
    mt_yn: str = Field(description="산 여부 0: 대지, 1: 산 (업로드 요청용)")
    bun: str = Field(description="지번 본번 4자리 (업로드 요청용)")
    ji: str = Field(description="지번 부번 4자리 (업로드 요청용)")


class AddressSearchResponse(_CamelModel):
    """주소 검색 결과 한 페이지"""

    items: list[AddressCandidate]
    total_count: int = Field(description="전체 결과 수")
    page: int = Field(description="현재 페이지")
