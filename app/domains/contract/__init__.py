"""계약 서류 OCR · 위험 분석 도메인. (Part: 계약 / 담당: 화영)

- schemas.py : 입출력 Pydantic 모델
- service.py : 비즈니스 로직 (Agent/LangChain에 의존하지 않음)
- tools.py   : service 함수를 Agent Tool로 노출 (TOOLS)
- router.py  : Agent 없이 단독 실행·테스트하기 위한 API
- public_router.py : 화면이 부르는 공개 API (/ai/v1/addresses, /ai/v1/documents)
- member.py  : 회원 확인 (공개 API용)
- document/  : 등기부 업로드·임시 저장소 (ai #61)
- client.py  : (필요 시) 도메인 전용 외부 API Client
- models.py  : (필요 시) DB 모델 (jipge_ai 스키마, Alembic 마이그레이션)
- config.py  : (필요 시) 도메인 전용 환경 변수 (env_prefix="CONTRACT_")
- prompts.py : (필요 시) 도메인 전용 프롬프트

이 패키지는 app.agent 및 다른 도메인을 import하지 않습니다.
"""
