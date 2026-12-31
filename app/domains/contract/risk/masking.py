"""위험분석 개인정보 마스킹. (담당: 화영)

규칙은 OCR·위험분석 설계서 11.2절을 따른다.

이름 (ai #110)
    개인: 첫 글자와 끝 글자만 남긴다. 2글자는 끝 글자를 가린다 (홍길동 → 홍*동, 김철 → 김*)
    법인: 그대로 둔다 (○○은행)
    holderType을 알 수 없으면 개인으로 보고 가린다

주소 (ai #65)
    카드·이력 목록: 주소와 동은 남기고 호수만 가린다
        mask_address_for_card("서울특별시 마포구 월드컵로 999", "101동", "1203")
        → "서울특별시 마포구 월드컵로 999, 101동 ****호"
    fallbackText·LLM: 시군구와 도로명(지번 주소면 법정동)만 남긴다
        mask_address_for_summary("서울특별시 마포구 월드컵로 999") → "마포구 월드컵로"
    보고서 상세(본인)는 원문을 쓰므로 여기서 다루지 않는다
"""

import re

# 권리자 유형 상수
HOLDER_PERSON = "PERSON"  # 개인
HOLDER_CORPORATION = "CORPORATION"  # 법인


def _mask_person_name(name: str) -> str:
    """
    개인 이름을 마스킹하는 함수

    마스킹 규칙:
    - 빈 값: 빈 문자열 반환
    - 1글자: 전체를 *로 마스킹
    - 2글자: 첫 글자만 남기고 마지막 글자는 *로 마스킹
    - 3글자 이상: 첫 글자와 마지막 글자만 남기고 중간 글자는 *로 마스킹
    """
    name = name.strip()
    if len(name) <= 1:
        return "*" if name else ""
    if len(name) == 2:
        return f"{name[0]}*"
    return f"{name[0]}{'*' * (len(name) - 2)}{name[-1]}"


def mask_holder(holder: str | None, holder_type: str | None) -> str:
    """
    권리자 유형에 따라 이름을 마스킹하는 함수

    마스킹 규칙:
    - 법인(CORPORATION): 이름을 마스킹하지 않고 그대로 반환
    - 개인(PERSON): 개인 이름 마스킹 적용
    - 유형이 None이거나 알 수 없는 값: 개인으로 간주하여 마스킹
    """
    holder = (holder or "").strip()
    if holder_type == HOLDER_CORPORATION:
        return holder
    return _mask_person_name(holder)


# ---------------------------------------------------------------------------
# 주소 (ai #65)
# ---------------------------------------------------------------------------

HIDDEN_HO = "****호"  # 카드에서 호수 대신 보여 주는 값

# 주소 문장 안의 호수 (예: 1203호, 제1203호, 지하101호, B101호, 나호).
# 앞은 띄어쓰기·기호이거나 "101동1203호"처럼 동·층이다. "3호관"처럼 뒤에 글자가 오면 호수가 아니다
_HO_IN_ADDRESS = re.compile(
    r"(?:(?<![0-9A-Za-z가-힣])|(?<=[동층]))(?:제\s*)?"
    r"(?:(?:지하|[Bb])?\s*[0-9]+(?:-[0-9]+)?|[가나다라마바사아자차카타파하])\s*호(?![0-9A-Za-z가-힣])"
)

# 시군구 이름 (예: 마포구, 수원시, 가상군)
_SIGUNGU_PATTERN = re.compile(r"[가-힣]+(?:시|군|구)")
# 시도 이름은 '시'로 끝나도 시군구가 아니다 (서울특별시, 부산광역시, 세종특별자치시)
_SIDO_SUFFIX_PATTERN = re.compile(r".+(?:특별시|광역시|특별자치시)")
# 시군구 다음에 오는 지명: 도로명(월드컵로, 월드컵로12길) 또는 읍·면·법정동·리·가
_PLACE_PATTERN = re.compile(r"[가-힣0-9]*[가-힣][가-힣0-9]*(?:로|길|읍|면|동|리|가)")


def strip_unit(address: str, dong: str | None, ho: str | None) -> str:
    """표시용 주소 끝에 붙은 동·호를 뗀다.

    화면은 "도로명주소 건물명 101동 1203호"처럼 동·호를 붙여 보내고, 동·호를 따로도 보낸다.
    떼지 않으면 보고서에 동·호가 두 번 나오고, 카드에서 호수가 가려지지 않는다.
    """
    text = address.strip()
    for value, suffix in ((ho, "호"), (dong, "동")):
        unit = (value or "").strip().removesuffix(suffix).strip()
        if unit:
            pattern = rf"(?:^|(?<=[\s,동층]))(?:제\s*)?{re.escape(unit)}\s*{suffix}+$"
            text = re.sub(pattern, "", text).rstrip(" ,")
    return text or address.strip()


def mask_address_for_card(address: str | None, dong: str | None, ho: str | None) -> str:
    """카드·이력 목록용 주소. 주소와 동은 남기고 호수는 가린다.

    address: 업로드 때 고른 표시 주소. 호수가 섞여 있어도 가린다.
    dong, ho: 업로드 때 입력한 동·호. 호수는 값이 있으면 HIDDEN_HO로 바꾼다.
    동은 화면에 보여 주는 값이라 입력한 글자를 그대로 쓰고, '동'으로 끝나지 않으면 붙인다.
    """
    address_text = _HO_IN_ADDRESS.sub(HIDDEN_HO, (address or "").strip())
    parts = [address_text]
    # 동과 호수를 담을 리스트
    unit = []
    dong_text = (dong or "").strip()
    # 동 입력값이 있으면 뒤에 동을 붙인다
    if dong_text:
        unit.append(dong_text if dong_text.endswith("동") else f"{dong_text}동")
    # 호수 마스킹 처리. 주소 안에서 이미 가렸으면 또 붙이지 않는다
    if (ho or "").strip() and HIDDEN_HO not in address_text:
        unit.append(HIDDEN_HO)
    # 동호수 합치기
    if unit:
        parts.append(" ".join(unit))
    return ", ".join(part for part in parts if part)


def mask_address_for_summary(address: str | None) -> str:
    """fallbackText·LLM용 주소. 시군구와 도로명(지번 주소면 법정동)만 남긴다.

    시군구나 그다음 지명을 찾지 못하면 ''을 돌려준다. 그때는 주소 없이 문장을 만든다.
    건물번호·지번·동·호는 넣지 않는다(설계서 11.2절).
    """
    tokens = (address or "").split()
    # 시군구가 있는 위치 찾기
    sigungu_at = [
        i
        for i, token in enumerate(tokens)
        if _SIGUNGU_PATTERN.fullmatch(token) and not _SIDO_SUFFIX_PATTERN.fullmatch(token)
    ]
    if not sigungu_at:
        return ""
    # 구가 두 단계면(수원시 영통구) 마지막 것을 쓴다
    last = sigungu_at[-1]
    # 마지막 시군구 바로 다음 단어 추출
    place = tokens[last + 1] if last + 1 < len(tokens) else ""
    # 다음 단어가 유효한 지명인지 검사
    if not _PLACE_PATTERN.fullmatch(place):
        return ""
    # 시군구와 지명만 연결해 반환
    return f"{tokens[last]} {place}"
