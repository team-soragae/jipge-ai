# jipge-ai

**집게(Jipge)** — 청년 1인 가구를 위한 개인 맞춤형 주거 AI Agent의 AI 서버입니다. (팀 소라게)

FastAPI, LangChain, LangGraph를 사용해 AI 추론, Agent 실행, 도메인 기능 호출을 담당합니다.

| Repository | 역할 |
|---|---|
| `jipge-frontend` | React 사용자 인터페이스 |
| `jipge-backend` | Spring Boot: 인증·인가, 사용자 데이터, 대화·결과의 영속 저장 |
| **`jipge-ai`** | **FastAPI: AI 추론, Agent 실행, 도메인 기능** |
| `jipge-infra` | 공통 배포 설정 (각 서비스의 Dockerfile은 서비스 Repository에 둠, 제안) |
| `jipge-docs` | 프로젝트 문서 (요구사항 정의서, 서버 간 인터페이스 명세, 협업 규칙) |

## 기술 스택

팀 확정 버전은 [jipge-infra VERSIONS.md](https://github.com/team-soragae/jipge-infra/blob/main/VERSIONS.md)를 따릅니다. (AI: Python 3.12, FastAPI 0.165.x)

| 구분 | 선택 | 선택 이유 |
|---|---|---|
| Python | 3.12 (`.python-version`) | AI·OCR 라이브러리 호환성이 가장 안정적인 버전 |
| 의존성 관리 | [uv](https://docs.astral.sh/uv/) + `pyproject.toml` + `uv.lock` | 빠른 설치, lock 파일로 팀원 간 버전 통일, Python 버전 자동 설치 |
| 웹 프레임워크 | FastAPI 0.165.x, Uvicorn | async 기반 API와 SSE 스트리밍, Pydantic 통합 |
| Agent | LangGraph, LangChain Core | StateGraph 기반 Agent와 Tool 인터페이스 (LLM 제공사 비종속) |
| 설정 | pydantic-settings | 환경 변수 타입 검증, `.env` 지원 |
| DB | PostgreSQL 17 (jipge-infra), SQLAlchemy 2 (async) + asyncpg, Alembic | `jipge_ai` 스키마의 AI 참조 데이터 관리, 마이그레이션 이력 관리 |
| Lint / Format | Ruff | Linter와 Formatter를 한 도구로 통일, 빠른 속도 |
| 테스트 | pytest, httpx(TestClient) | 표준적인 Python 테스트 도구, async 테스트는 anyio 플러그인 사용 |

> LLM 제공사는 아직 확정되지 않아 제공사별 SDK는 설치하지 않았습니다.

## 빠른 시작

### 1. 사전 준비

[uv](https://docs.astral.sh/uv/getting-started/installation/)를 설치합니다.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh    # macOS / Linux
```

### 2. 설치

```bash
git clone https://github.com/team-soragae/jipge-ai.git
cd jipge-ai
uv sync                  # Python 3.12 설치 + .venv 생성 + 의존성 설치 (uv.lock 기준)
cp .env.example .env     # 로컬 환경 변수 (필요한 값만 수정)
```

### 3. DB 준비 (DB를 사용하는 작업만)

DB는 [jipge-infra](https://github.com/team-soragae/jipge-infra)의 Docker로 실행합니다. DB를 쓰지 않는 기능은 이 단계 없이도 실행·테스트할 수 있습니다.

```bash
# jipge-infra 폴더에서
docker compose up -d

# jipge-ai 폴더에서
# .env의 DB_PASSWORD에 jipge-infra/.env의 JIPGE_AI_DB_PASSWORD 값을 적은 뒤
uv run alembic upgrade head   # jipge_ai 스키마에 마이그레이션 적용
```

### 4. 서버 실행

```bash
uv run uvicorn app.main:app --reload
```

- Health Check: http://localhost:8000/health (프로세스 상태)
- Readiness: http://localhost:8000/health/ready (DB 연결까지 확인, 실패 시 503)
- API 문서(Swagger): http://localhost:8000/docs (`APP_ENV=prod`에서는 비활성화)

### 5. 테스트 · 린트

```bash
uv run pytest                      # 기능 테스트 (실제 LLM·외부 API 호출 테스트 제외)
uv run pytest -m llm               # 실제 LLM·외부 API 호출 테스트만 실행
uv run pytest -m db                # DB가 필요한 테스트만 실행 (DB 준비 후)
uv run pytest tests/domains/housing  # 특정 영역만 실행

uv run ruff check .                # 린트
uv run ruff check . --fix          # 자동 수정 가능한 항목 수정
uv run ruff format .               # 포맷
```

### 6. AI 성능 평가

```bash
uv run python -m evals.<영역>.run --dataset evals/<영역>/datasets/<파일>.jsonl
```

평가 구조와 규칙은 [evals/README.md](evals/README.md)를 참고하세요.

## 디렉터리 구조

```
jipge-ai/
├── app/
│   ├── main.py               # FastAPI 진입점 (라우터·예외 핸들러·로깅·Request ID)
│   ├── api/
│   │   ├── router.py         # /api/v1 라우터 모음 (모든 도메인 라우터 등록 완료)
│   │   ├── health.py         # GET /health
│   │   └── agent.py          # Agent 대화 API (SSE 예정)          [에이전트]
│   ├── core/                 # 설정, 로깅, 공통 예외, Request ID 미들웨어 [공통]
│   ├── schemas/              # 여러 모듈이 공유하는 API 스키마      [공통]
│   ├── db/                   # ORM Base, 엔진·세션, 모델 모음       [공통]
│   ├── clients/              # 공용 외부 API Client (Backend 등)    [에이전트]
│   ├── agent/                # LangGraph Agent (state, schemas, graph) [에이전트]
│   ├── tools/                # 공통 Tool 규약(base) + Tool Registry [에이전트]
│   └── domains/
│       ├── housing/          # 주거 유형 비교·지역 추천·주거비 계산  [추천]
│       ├── policy/           # 주거지원 정책 검색·자격 판정        [정책]
│       └── contract/         # 계약 서류 OCR·위험 분석             [계약]
├── migrations/               # Alembic 마이그레이션 (jipge_ai 스키마)
├── tests/                    # 기능 테스트 (app 구조를 따름)
├── evals/                    # AI 성능 평가 (영역별 datasets / run.py / results)
├── .github/                  # Issue·PR 템플릿
├── CONTRIBUTING.md           # 협업 가이드 (Projects, 브랜치, PR, 리뷰, Merge)
├── pyproject.toml / uv.lock / .python-version / alembic.ini
└── .env.example
```

### 담당 영역 (GitHub Projects의 Part)

| Part | 디렉터리 | 담당 |
|---|---|---|
| 추천 | `app/domains/housing/` | 혜빈 |
| 정책 | `app/domains/policy/` | 용현 |
| 계약 | `app/domains/contract/` | 화영 |
| 에이전트 | `app/agent/`, `app/tools/` | 소민 |
| 공통 | `app/core/`, `app/schemas/` | 공통 (변경 시 소민 리뷰) |
| 플랫폼 | `jipge-backend` Repository | 현식 |

### 모듈 의존 방향

```
api ──▶ agent ──▶ tools(registry) ──▶ domains/* ──▶ core
 └──────────────────────────────────▶ domains/*/router  (Agent 없이 직접 호출)
```

- `domains/*`는 `agent`와 다른 도메인을 import하지 않습니다.
- `agent`는 도메인 기능을 `tools/registry`를 통해서만 호출합니다.

## 도메인 개발 방법

각 도메인은 Agent 없이 독립적으로 개발하고 테스트할 수 있습니다. 예시는 `housing` 기준입니다.

| 파일 | 작성 내용 |
|---|---|
| `schemas.py` | 입력·출력 Pydantic 모델 |
| `service.py` | `async def 함수(req: 입력모델) -> 출력모델` 비즈니스 로직 |
| `router.py` | 단독 실행 API (`/api/v1/housing/...`) |
| `tools.py` | `make_tool()`로 service 함수를 감싸 `TOOLS`에 추가 → Agent가 사용 |
| `models.py` (선택) | DB 모델 (`jipge_ai` 스키마, 테이블 이름은 `<도메인>_` 접두사) |
| `client.py` (선택) | 도메인 전용 외부 API Client |
| `config.py` (선택) | 도메인 전용 환경 변수 |
| `tests/domains/housing/` | 기능 테스트 |
| `evals/housing/` | AI 성능 평가 |

### Tool 등록

```python
# app/domains/housing/tools.py
from app.domains.housing.service import recommend_regions
from app.tools.base import Domain, make_tool

TOOLS = [
    make_tool(
        recommend_regions,
        name="housing_recommend_regions",  # <도메인>_<동작> snake_case
        description="사용자 조건에 맞는 거주 지역을 추천합니다.",
        domain=Domain.HOUSING,
    ),
]
```

- Tool 이름은 `<도메인>_<동작>` 형식입니다. 규칙에 맞지 않으면 등록 시 오류가 납니다.
- 입력 모델의 `Field(description=...)`이 LLM에 전달되는 인자 설명이 됩니다.
- 실패 시 `app.core.exceptions`의 예외(`DomainError`, `ExternalAPIError` 등)를 raise 합니다.

### 도메인 전용 환경 변수

`app/core/config.py`를 수정하지 않고 도메인 폴더에 별도 설정을 둡니다.

```python
# app/domains/housing/config.py
from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class HousingSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="HOUSING_", extra="ignore")

    some_api_key: SecretStr | None = None  # .env: HOUSING_SOME_API_KEY=...


@lru_cache
def get_housing_settings() -> HousingSettings:
    return HousingSettings()
```

`.env.example`의 해당 도메인 섹션에 변수 이름만 추가합니다. (값은 비워둡니다)

## DB 마이그레이션

AI 서버는 PostgreSQL의 **`jipge_ai` 스키마만** 사용합니다. `jipge_back`(Spring Boot)에는 접근하지 않습니다.

- 저장 대상은 AI가 소유한 참조 데이터입니다. (예: 정책 문서 임베딩, 지역·시세 공공데이터, 계약 위험 기준 데이터)
- 사용자 프로필, 대화 기록, 분석 결과 등 **사용자 데이터는 jipge-backend가 저장**하므로 여기에 두지 않습니다.
- 확장(`postgis`, `vector`)은 jipge-infra가 설치합니다. 마이그레이션에서 만들지 않습니다.

### 모델 정의

```python
# app/domains/policy/models.py
from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PolicyDocument(Base):
    __tablename__ = "policy_documents"  # <도메인>_ 접두사

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
```

pgvector·PostGIS 컬럼이 필요하면 해당 도메인 PR에서 `pgvector`, `geoalchemy2` 패키지를 추가합니다.

### 마이그레이션 명령

```bash
uv run alembic revision --autogenerate -m "add policy documents"   # 모델 변경 → 마이그레이션 생성
uv run alembic upgrade head        # 최신으로 적용
uv run alembic downgrade -1        # 한 단계 되돌리기
uv run alembic current             # 현재 적용된 리비전
uv run alembic check               # 모델과 DB 사이에 반영 안 된 변경이 있는지 확인
uv run alembic upgrade head --sql  # DB 연결 없이 실행될 SQL만 출력
```

### 규칙

- 자동 생성된 마이그레이션은 **반드시 직접 검토**합니다. 특히 vector·geometry 타입, 인덱스, 컬럼 이름 변경(삭제 후 생성으로 잡힘)을 확인합니다.
- `upgrade()`와 `downgrade()`를 모두 작성하고, 로컬에서 `upgrade head → downgrade -1 → upgrade head` 왕복을 확인합니다.
- 이미 `dev`에 Merge된 마이그레이션 파일은 수정하지 않고, 새 마이그레이션을 추가합니다.
- 다른 사람과 동시에 마이그레이션을 만들면 이력이 갈라집니다(head 2개). `uv run pytest`의 `test_migrations_have_single_head`가 이를 잡아내며, `dev`를 반영한 뒤 자신의 마이그레이션 `down_revision`을 최신 head로 수정합니다.

### 새 도메인 추가

1. `app/domains/<new>/`를 기존 도메인과 같은 구성으로 만듭니다.
2. `app/tools/base.py`의 `Domain`에 값을 추가합니다.
3. `app/tools/registry.py`, `app/api/router.py`, `app/db/models.py`에 각각 한 줄씩 추가합니다.
4. `tests/domains/<new>/`, `evals/<new>/`를 만듭니다.

## 공통 규약

- **에러 응답**: `{code, message, detail, request_id}` (jipge-backend와 최종 합의 전 잠정안)
- **Request ID**: `X-Request-ID` 헤더를 이어받거나 새로 생성하고(`app/core/middleware.py`), 모든 로그·에러 응답·응답 헤더에 포함합니다. 요청 로그에는 상태 코드와 소요 시간이 함께 남습니다.
- **로깅**: `logging.getLogger(__name__)`을 사용합니다. 개인정보는 로그에 남기지 않습니다.

## 협업

브랜치 전략, 커밋 규칙, Issue·PR 작성, 리뷰, Merge 규칙은 [CONTRIBUTING.md](CONTRIBUTING.md)를 참고하세요.
팀 공통 규칙의 기준 문서는 jipge-docs의 「집게(Jipge) Git 협업 규칙」입니다.

- GitHub Projects: [[집게] 주거 AI 에이전트](https://github.com/orgs/team-soragae/projects/1)
