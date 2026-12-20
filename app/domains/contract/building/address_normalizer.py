"""동/호 입력값 정규화. (ai #82, 담당: 화영)

건축물대장의 동·호와 비교할 수 있도록 사용자 입력을 같은 모양으로 맞춘다.

정책
  - 동과 호는 입력칸을 나눠서 따로 받는다
  - 정규화는 공백 제거, 대문자 통일, 등기부 표기의 '제' 제거, 끝의 '동'/'호' 제거,
    앞의 지하 표기('지하', '지')를 'B'로 통일만 한다
"""

import re


def _base(text: str | None) -> str:
    """공백 제거 + 대문자 + '제' 제거"""
    s = re.sub(r"\s+", "", str(text or "")).upper()
    return re.sub(r"제(?=[0-9A-Z])", "", s)


def normalize_dong(text: str | None) -> str:
    return re.sub(r"동$", "", _base(text))


def normalize_ho(text: str | None) -> str:
    s = re.sub(r"호$", "", _base(text))
    return re.sub(r"^(지하|지)", "B", s)
