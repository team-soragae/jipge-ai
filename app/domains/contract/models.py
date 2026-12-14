"""contract 도메인 DB 모델. (담당: 화영)

`app.db.base.Base`를 상속해 정의하며, 테이블 이름은 `contract_` 접두사를 붙입니다.
예: 계약 위험 조항 기준 데이터
사용자 데이터(프로필, 대화 기록, 분석 결과)는 jipge-backend 소관이므로 저장하지 않습니다.

모델을 추가·변경한 뒤: uv run alembic revision --autogenerate -m "<변경 내용>"
"""
