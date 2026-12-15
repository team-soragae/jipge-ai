# 협업 가이드 (jipge-ai)

> 팀 공통 규칙은 「집게(Jipge) Git 협업 규칙」(jipge-docs)을 따릅니다. 이 문서는 jipge-ai에 적용하는 방법을 정리한 것입니다.
>
> **표기 안내**: ✅ 확정 = 팀에서 이미 정한 규칙, 💡 제안 = 팀 합의가 필요한 권장안

## 1. 기본 원칙

- 모든 작업은 **Issue를 기준**으로 관리합니다. 작은 수정도 관련 Issue에 연결하거나 새 Issue를 만듭니다.
- **하나의 PR은 하나의 목적**만 담습니다. 리팩토링과 기능 변경을 섞지 않습니다.
- 다른 담당자의 코드나 공통 인터페이스를 바꿀 때는 해당 담당자와 먼저 협의합니다.
- 실제 개인정보, 등기부 원본, 인증 토큰, API Key, 운영 DB 덤프는 커밋하지 않습니다.
  모든 Repository가 Public이므로 평가 데이터도 합성·비식별 데이터만 사용합니다.

## 2. GitHub Projects

- **Project**: [[집게] 주거 AI 에이전트](https://github.com/orgs/team-soragae/projects/1)
- Issue의 진행 상태와 관리 정보는 모두 Project 필드로 관리합니다. **Issue와 PR 본문에는 중복해서 적지 않습니다.**

| 필드 | 값 | 설정 시점 |
|---|---|---|
| Status | Backlog / Todo / In progress / In review / Done | 작업 흐름에 따라 변경 |
| Priority | P0 / P1 / P2 | Issue 등록 시 |
| Part | 추천 / 정책 / 계약 / 에이전트 / 플랫폼 / 공통 | Issue 등록 시 |
| Iteration | Project에 설정된 기존 반복 주기 사용 | 스프린트 계획 시 |
| Assignees | 작업 담당자 | Todo로 옮길 때 |
| Parent issue / Sub-issues | 큰 작업은 하위 Issue로 분할 | 필요 시 |

💡 작업이 막힌 상태(Blocked)는 Status가 아니라 라벨로 표시합니다. (라벨 정책 확정 후 적용)

### Part ↔ 디렉터리 ↔ 담당자 ✅

| Part | 디렉터리 | 커밋 scope | 담당 |
|---|---|---|---|
| 추천 | `app/domains/housing/`, `tests/domains/housing/`, `evals/housing/` | `housing` | 혜빈 |
| 정책 | `app/domains/policy/`, `tests/domains/policy/`, `evals/policy/` | `policy` | 용현 |
| 계약 | `app/domains/contract/`, `tests/domains/contract/`, `evals/contract/` | `contract` | 화영 |
| 에이전트 | `app/agent/`, `app/tools/`, `app/api/agent.py`, `app/clients/`, `evals/agent/` | `agent`, `tools` | 소민 |
| 공통 | `app/core/`, `app/schemas/`, `app/db/`, `migrations/env.py`, `app/main.py`, `app/api/router.py`, 설정 파일 | `core`, `api`, `db`, `eval` | 공통 (변경 시 소민 리뷰) |
| 플랫폼 | 별도 Repository `jipge-backend` | — | 현식 |

## 3. 작업 흐름

```
Issue 생성 → Project 등록·필드 설정 → 담당자 할당(Todo) → 브랜치 생성(In progress)
→ PR 생성(In review) → 리뷰·승인 → Squash and merge(소민) → Issue 종료(Done)
```

### ① Issue 생성
1. `jipge-ai` → **Issues → New issue**에서 템플릿을 선택합니다.
   - `[FEAT]` 기능 개발 / `[BUG]` 오류 수정 / `[TASK]` 설계·조사·환경 설정·평가·리팩토링·문서
   - 영역은 제목에 쓰지 않고 Project의 **Part** 필드로 구분합니다.
2. 관련 요구사항 ID, 작업 내용, 완료 조건, 산출물을 적습니다.
   - 🔴 표시는 **요구사항 정의서에서 필수로 지정된 산출물에만** 붙입니다.

### ② Project 등록 및 필드 설정
1. Issue 오른쪽 사이드바의 **Projects**에서 `[집게] 주거 AI 에이전트`를 선택합니다.
2. **Part**와 **Priority**를 설정하고, Status는 **Backlog**로 둡니다.
3. 스프린트에 포함되면 **Iteration**을 지정하고 Status를 **Todo**로 바꿉니다.

### ③ 담당자 할당
- 사이드바 **Assignees**에 담당자를 지정합니다. 원칙적으로 Part 담당자가 맡습니다.
- 다른 Part 디렉터리를 수정해야 하면 해당 담당자와 Issue 댓글로 먼저 협의합니다.

### ④ 브랜치 생성 → Status: In progress
항상 최신 `dev`에서 분기합니다.

```bash
git switch dev
git pull --ff-only origin dev
git switch -c feat/12-agent-intent-routing
```

브랜치 이름: `<type>/<issue-number>-<short-description>` (영문 소문자와 하이픈, Issue 번호는 jipge-ai 기준)

| 브랜치 | 용도 |
|---|---|
| `main` | 검수된 통합 코드, 배포 기준 브랜치 (직접 Push 금지) ✅ |
| `dev` | 기본 브랜치, 개발 통합 (직접 Push 금지) ✅ |
| `feat/*` | 기능 개발 |
| `fix/*` | 버그 수정 |
| `refactor/*` | 동작 변경 없는 구조 개선 |
| `docs/*` | 문서 수정 |
| `test/*` | 테스트·평가 추가 |
| `chore/*` | 설정·의존성·CI 등 관리 작업 |
| `hotfix/*` | 긴급 운영 장애 수정 |

```
feat/12-agent-intent-routing
feat/15-policy-judge
fix/23-card-state-sync
test/30-contract-ocr-eval
chore/3-ci-setup
```

### ⑤ 커밋

형식: `<type>(<scope>): <subject>`

- scope는 jipge-ai에서 도메인 식별을 위해 사용을 권장합니다. (위 Part 표의 "커밋 scope" 참고)
- 제목은 한글 또는 영어로 구체적으로 작성합니다. 72자 이내를 권장하고 마침표는 생략합니다.
- 변경 이유가 복잡하면 본문에 작성하고, 관련 Issue는 `Refs #12`로 연결합니다.
- 하나의 커밋에는 논리적으로 독립된 변경 하나만 담습니다.

| Type | 의미 |
|---|---|
| `feat` | 기능 추가·변경 |
| `fix` | 버그 수정 |
| `refactor` | 동작 변경 없는 구조 개선 |
| `docs` | 문서 변경 |
| `test` | 테스트·평가 추가·수정 |
| `style` | 포맷 등 동작과 무관한 변경 |
| `perf` | 성능 개선 |
| `build` | 빌드·의존성 변경 (`pyproject.toml`, `uv.lock`) |
| `ci` | CI/CD 설정 변경 |
| `chore` | 기타 관리 작업 |
| `revert` | 기존 변경 되돌리기 |

```
feat(agent): 복합 요청 의존성 분석 추가
fix(policy): 누락 자산 입력을 null로 전달
test(contract): 특약 위험 분석 평가 데이터셋 추가
build(housing): 좌표 변환 라이브러리 추가
feat(api)!: 카드 응답 스키마 변경
```

호환성이 깨지는 변경은 type 뒤에 `!`를 붙이고, PR에 변경 영향을 설명합니다. 필요하면 커밋 본문에 `BREAKING CHANGE: ...`를 남깁니다.

### ⑥ PR 생성 → Status: In review
1. 최신 `dev`를 반영하고 로컬 검사를 통과시킵니다.
   ```bash
   git fetch origin
   git merge origin/dev          # 충돌 해결 후 다시 테스트
   uv run ruff format .
   uv run ruff check .
   uv run pytest
   git push -u origin feat/12-agent-intent-routing
   ```
2. **base 브랜치를 `dev`** 로 지정해 PR을 만들고 템플릿을 작성합니다.
   - **PR 제목은 커밋 형식을 따릅니다.** (예: `feat(agent): 복합 요청 의존성 분석 추가`) Squash merge하면 PR 제목이 그대로 `dev`의 커밋 메시지가 됩니다.
   - 같은 Repository의 Issue는 `Closes #12`로 연결합니다. `dev`가 기본 브랜치이므로 Merge되면 Issue가 자동으로 닫힙니다.
   - 다른 Repository의 Issue는 `Refs team-soragae/jipge-backend#5` 형식으로 연결합니다.
   - 여러 PR이 필요한 Issue는 마지막 PR에서만 `Closes`를 사용하고, 나머지는 `Refs #12`를 씁니다.
   - 진행 중인 작업을 공유할 때는 Draft PR을 사용합니다.
3. 사이드바 **Reviewers**에 리뷰어를 지정합니다.

💡 PR은 가능한 한 작게 유지합니다. 자동 생성 파일(`uv.lock` 등)을 제외하고 400줄 이하를 권장합니다. (절대 기준은 아님)

### ⑦ 리뷰
- PR 작성자 외 **최소 1명 승인**이 필요합니다. ✅
- 승인 후 코드가 바뀌면 **다시 승인**받아야 합니다. ✅
- 모든 리뷰 대화(Conversation)를 **해결(Resolve)** 해야 Merge할 수 있습니다. ✅
- API·Tool·카드·SSE·DB 스키마를 바꾸는 PR은 **영향받는 담당자의 리뷰**를 추가로 받습니다.
- 프롬프트를 바꾸는 PR은 변경 전후 평가 결과를 첨부합니다. (PR 템플릿의 "영향 범위" 참고)
- 미해결 리뷰 의견, 테스트 실패, 보안 문제가 있으면 Merge하지 않습니다.
- 💡 리뷰어 선정: 도메인 PR은 소민(통합 담당)과 다른 도메인 담당자 1명, 공통 영역 PR은 소민.

### ⑧ Merge ✅
- 최종 Merge는 **소민**이 합니다.
- Feature 브랜치 → `dev`: **Squash and merge**
- `dev` → `main`: **Merge commit** (배포 시점)
- Rebase merge와 Auto-merge는 사용하지 않습니다.
- `main`, `dev`에는 직접 Push하지 않습니다.
- Merge 후 작업 브랜치는 삭제하고, 로컬 `dev`를 갱신합니다.

### ⑨ Done 처리
- Merge되면 연결된 Issue가 닫힙니다.
- Project의 Status가 자동으로 **Done**이 되는지는 Project의 Workflows 설정(`Item closed`, `Pull request merged`)에 따라 다릅니다. 자동으로 바뀌지 않았다면 직접 **Done**으로 변경합니다.

## 4. Git 사용 주의 사항

- 공용 브랜치(`main`, `dev`)에는 강제 Push하지 않습니다. 개인 작업 브랜치의 rebase가 꼭 필요하면 협의 후 `--force-with-lease`만 사용합니다.
- 충돌은 작업자가 해결합니다. 다른 사람의 변경을 지우는 방식으로 해결하지 않습니다.
- `git add .` 전에 `git status`로 변경 목록과 민감정보 포함 여부를 확인합니다.

## 5. 충돌을 줄이는 규칙

- **자기 Part 디렉터리 안에서 작업합니다.** 라우터와 Tool Registry에는 3개 도메인이 미리 등록되어 있어, 공용 파일을 수정할 필요가 거의 없습니다.
- **도메인 간 import를 금지합니다.** `app/domains/<A>`는 `app/domains/<B>`와 `app/agent`를 import하지 않습니다. 도메인 간 연계는 Agent가 담당합니다.
- **의존성 추가는 작은 PR로 분리**하고(`build(<scope>): ...`) PR 본문에 추가 이유를 적습니다.
  - `uv.lock` 충돌은 손으로 고치지 않습니다. `dev`를 반영한 뒤 `uv lock`으로 다시 생성합니다.
- **DB 마이그레이션**은 PR당 도메인별로 작게 만들고, `dev`에 Merge된 마이그레이션 파일은 수정하지 않습니다.
  head가 2개로 갈라지면(`test_migrations_have_single_head` 실패) `dev`를 반영한 뒤 자신의 `down_revision`을 최신 head로 고칩니다. (README "DB 마이그레이션" 참고)
- **환경 변수**는 도메인별 접두사(`HOUSING_`, `POLICY_`, `CONTRACT_`)를 사용하고 `.env.example`의 자기 섹션에만 추가합니다.
- 작업이 길어지면 `dev`를 자주 반영합니다. (`git fetch origin && git merge origin/dev`)

## 6. Repository 간 변경

- 다른 Repository와 맞물리는 인터페이스(API, SSE 이벤트, 카드, 에러 응답)를 바꾸기 전에 **jipge-docs의 관련 명세를 먼저 수정**하고 사용하는 쪽 담당자와 협의합니다.
- 호환되는 변경을 먼저 배포하고, 사용하는 쪽이 전환한 뒤 이전 필드를 제거합니다.
- 여러 Repository에 걸친 PR은 서로 링크하고, Merge·배포 순서와 호환성을 PR에 적습니다.

## 7. 보안 및 개인정보

- API Key, 비밀번호, 토큰은 `.env`에만 둡니다. `.env`는 git에서 제외되어 있고, `.env.example`에는 변수 이름과 가상 값만 적습니다.
- 실제 사용자 정보, 실제 계약서·등기부 원본은 코드, 테스트, 평가 데이터, Issue, PR, 로그에 올리지 않습니다.
- 로그에 사용자 입력 원문이나 OCR 결과 원문을 그대로 남기지 않습니다.
- 비밀정보가 커밋되었다면 **즉시 폐기하고 재발급**한 뒤 노출 범위를 확인합니다. 커밋 삭제만으로는 해결되지 않습니다.
