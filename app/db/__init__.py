"""DB 공통 기반: 모델 Base, 엔진·세션. (Part: 공통)

- AI 서버는 PostgreSQL의 `jipge_ai` 스키마만 사용합니다.
  `jipge_back`(Spring Boot) 스키마에는 접근하지 않습니다.
- 사용자 데이터(프로필, 대화 기록, 분석 결과)는 jipge-backend 소관이므로 여기에 저장하지 않습니다.
- 테이블은 각 도메인의 `app/domains/<도메인>/models.py`에 정의하고 Alembic으로 마이그레이션합니다.
"""
