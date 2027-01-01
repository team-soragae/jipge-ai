"""위험 판정: 등기부 항목 판정, 매매 시세 산정, 보증금 비율, 등급 집계, 마스킹, 보고서. (담당: 화영)

- analysis.py      : 분석 실행. 아래 부품을 순서대로 부르고 저장할 값을 만든다 (ai #63)
- risk_rules.py    : 등기부 항목 판정, 전체 등급 집계 (ai #110)
- masking.py       : 권리자 이름 마스킹 (ai #110), 주소 마스킹 (ai #65)
- sale_price.py    : 매매 시세 산정, 시세 표 조회 (ai #122)
- deposit_ratio.py : 보증금 비율 판정 (ai #122)
- report.py        : 보고서 조립 (ai #65)
- report_card.py   : 결과 카드(RiskReportCard) 만들기 (ai #65)
- report_query.py  : 저장된 보고서에서 질문과 관련된 부분 꺼내기 (ai #67)
"""
