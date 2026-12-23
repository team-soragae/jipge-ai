"""위험분석 개인정보 마스킹. (담당: 화영)

규칙은 OCR·위험분석 설계서 11.2절을 따른다.
    개인: 첫 글자와 끝 글자만 남긴다. 2글자는 끝 글자를 가린다 (홍길동 → 홍*동, 김철 → 김*)
    법인: 그대로 둔다 (○○은행)
    holderType을 알 수 없으면 개인으로 보고 가린다
"""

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
