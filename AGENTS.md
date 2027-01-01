# AGENTS.md — jipge-ai

> 먼저 공통 규칙 `../jipge-docs/agents/common.md`를 읽는다(없으면 https://github.com/team-soragae/jipge-docs 를 옆에 클론). 이 파일은 jipge-ai에만 해당하는 규칙이다. 자세한 협업 절차는 [CONTRIBUTING.md](CONTRIBUTING.md), 설치·구조는 [README.md](README.md)를 따른다.

jipge-ai는 FastAPI AI 서버다. LangGraph Agent, 도메인 Tool(지역추천·지원정책·위험분석), SSE, OCR, RAG를 담당한다. 머지 담당은 소민.

## 1. 명령어

모든 명령은 uv로 실행한다. `pip`나 `requirements.txt`는 쓰지 않는다.

```bash
uv sync                                  # Python 3.12 + 의존성 설치 (uv.lock 기준)
uv run uvicorn app.main:app --reload     # 개발 서버 (포트 8000)
uv run pytest                            # 기본 테스트 (실제 LLM·외부 API 호출 제외)
uv run pytest -m db                      # DB가 필요한 테스트 (jipge-infra DB 실행 후)
uv run pytest -m llm                     # 실제 LLM·외부 API 호출 테스트 (사람이 요청할 때만)
uv run ruff check .                      # 린트
uv run ruff format .                     # 포맷
uv run alembic upgrade head              # jipge_ai 스키마 마이그레이션 적용
```

작업을 마치면 최소 `uv run ruff format --check .`, `uv run ruff check .`, `uv run pytest`를 돌리고 결과를 보고한다.

## 2. 폴더별 담당 (Part)

자기 담당이 아닌 폴더를 고쳐야 하면 먼저 사람에게 알린다.

| Part | 폴더 | 커밋 scope | 담당 |
| --- | --- | --- | --- |
| 추천 | `app/domains/housing/`, `tests/domains/housing/`, `evals/housing/` | `housing` | 혜빈 |
| 정책 | `app/domains/policy/`, `tests/domains/policy/`, `evals/policy/` | `policy` | 용현 |
| 계약 | `app/domains/contract/`, `tests/domains/contract/`, `evals/contract/` | `contract` | 화영 |
| 에이전트 | `app/agent/`, `app/tools/`, `app/api/agent.py`, `app/clients/`, `evals/agent/` | `agent`, `tools` | 소민 |
| 공통 | `app/core/`, `app/schemas/`, `app/db/`, `migrations/env.py`, `app/main.py`, `app/api/router.py`, 설정 파일 | `core`, `api`, `db`, `eval` | 공통 (변경 시 소민 리뷰) |

## 3. 구조 규칙

- 의존 방향: `api → agent → tools(registry) → domains/* → core`.
- Valkey는 진입점(`app/api`, `app/domains/*/router.py`, `app/tools`, 배치 모듈)에서 `app.clients.valkey.get_valkey()`로 받아 도메인 함수에 `Redis` 인자로 넘긴다. 도메인 함수는 `get_valkey`를 직접 부르지 않는다. 키는 용도 접두사(`commute:` 등)로 시작하고, 여러 키를 지울 때는 `KEYS` 대신 `SCAN`을 쓴다.
- `app/domains/<A>`는 다른 도메인과 `app/agent`를 **import하지 않는다.** 도메인 간 연계는 Agent가 맡는다.
- Agent는 도메인 기능을 `tools/registry`를 통해서만 호출한다. 도메인 판정 결과를 Agent가 바꾸지 않는다.
- 라우터와 Tool Registry에는 3개 도메인이 이미 등록되어 있다. 공용 파일을 고치지 않고 자기 도메인 폴더 안에서 작업한다.
- Tool·API 경계는 Pydantic 스키마로 검증한다. LLM이 만든 입력도 검증한다. `user_id`는 인증 정보에서 받고 LLM이 만들지 않는다.
- 금액·날짜·판정 같은 핵심 결과는 Tool 반환값을 그대로 보존한다. 카드 = Tool 결과, LLM은 설명만.
- LLM·임베딩을 부르는 코드는 반드시 `app.core.llm_log.record_call()`도 부른다. 질문과 결과 원문은 넘기지 않는다. 대화 턴 밖에서 도는 적재 배치는 대상이 아니다.
- 동기 OCR·CPU 작업이나 블로킹 HTTP를 이벤트 루프에서 직접 실행하지 않는다. 모듈 import 시 외부 API를 호출하지 않는다.

## 4. DB 마이그레이션 (Alembic)

- 대상은 `jipge_ai` 스키마뿐이다. `migrations/env.py`가 다른 스키마를 비교 대상에서 빼고 있으니 이 설정을 바꾸지 않는다.
- 마이그레이션은 도메인별로 작게 만든다. `dev`에 머지된 마이그레이션 파일은 고치지 않는다.
- head가 2개가 되면(`test_migrations_have_single_head` 실패) `dev`를 반영한 뒤 자기 `down_revision`을 최신 head로 고친다.
- PostGIS·pgvector 확장을 마이그레이션에서 만들지 않는다(infra가 설치).

## 5. 의존성·환경 변수

- 의존성 추가는 작은 PR로 분리한다(`build(<scope>): ...`). `uv.lock` 충돌은 손으로 고치지 않고 `dev` 반영 후 `uv lock`으로 다시 만든다.
- 환경 변수는 도메인 접두사(`HOUSING_`, `POLICY_`, `CONTRACT_`)를 쓰고 `.env.example`의 자기 섹션에만 추가한다.
- 로컬 DB는 `localhost:15432`, 계정 `jipge_ai`. 비밀번호는 `jipge-infra/.env`의 `JIPGE_AI_DB_PASSWORD`.

## 6. 테스트·평가

- `tests/`: 기능 검증(단위·통합·계약). 일반 테스트는 외부 API를 Mock으로 대체하고, 실제 호출 테스트에는 `llm` 마커를 붙인다.
- `evals/<영역>/`: AI 성능 평가(datasets / run.py / results). 데이터셋은 합성·비식별 데이터만.
- 프롬프트를 바꾸면 변경 전후와 평가 결과를 PR에 남긴다.
