"""주거 유형 비교 · 지역 추천 · 주거비 계산 도메인. (Part: 추천 / 담당: 혜빈)

- schemas.py : 입출력 Pydantic 모델
- service.py : 비즈니스 로직 (Agent/LangChain에 의존하지 않음)
- tools.py   : service 함수를 Agent Tool로 노출 (TOOLS)
- router.py  : Agent 없이 단독 실행·테스트하기 위한 API
- client.py  : (필요 시) 도메인 전용 외부 API Client
- models.py  : (필요 시) DB 모델 (jipge_ai 스키마, Alembic 마이그레이션)
- config.py  : (필요 시) 도메인 전용 환경 변수 (env_prefix="HOUSING_")
- prompts.py : (필요 시) 도메인 전용 프롬프트

이 패키지는 app.agent 및 다른 도메인을 import하지 않습니다.
"""
