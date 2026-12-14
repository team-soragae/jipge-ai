# 협업 가이드 (jipge-ai)

> **표기 안내**: ✅ 확정 = 팀에서 이미 정한 규칙, 💡 제안 = 팀 합의가 필요한 권장안

## 1. GitHub Projects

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

### Part ↔ 디렉터리 ↔ 담당자 ✅

| Part | 디렉터리 | 담당 |
|---|---|---|
| 추천 | `app/domains/housing/`, `tests/domains/housing/`, `evals/housing/` | 혜빈 |
| 정책 | `app/domains/policy/`, `tests/domains/policy/`, `evals/policy/` | 용현 |
| 계약 | `app/domains/contract/`, `tests/domains/contract/`, `evals/contract/` | 화영 |
| 에이전트 | `app/agent/`, `app/tools/`, `app/api/agent.py`, `app/clients/`, `evals/agent/` | 소민 |
| 공통 | `app/core/`, `app/schemas/`, `app/main.py`, `app/api/router.py`, 설정 파일 | 공통 (변경 시 소민 리뷰) |
| 플랫폼 | 별도 Repository `jipge-backend` | 현식 |

## 2. 작업 흐름

```
Issue 생성 → Project 등록·필드 설정 → 담당자 할당(Todo) → 브랜치 생성(In progress)
→ PR 생성(In review) → 리뷰·승인 → Squash and merge(소민) → Issue 종료(Done)
```

### ① Issue 생성
1. `jipge-ai` → **Issues → New issue**에서 템플릿을 선택합니다.
   - `[FEAT]` 기능 개발 / `[BUG]` 오류 수정 / `[TASK]` 설계·조사·환경 설정·평가·리팩토링·문서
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
git switch dev && git pull origin dev
git switch -c feat/12-region-recommend
```

| 접두사 ✅ | 용도 |
|---|---|
| `feat/*` | 신규 기능 개발 |
| `fix/*` | 오류 수정 |
| `refactor/*` | 구조 개선 |
| `docs/*` | 문서 작성 및 수정 |
| `chore/*` | 환경 설정 및 기타 작업 |

💡 브랜치 이름 형식은 `<접두사>/<이슈번호>-<짧은-설명>`을 권장합니다. (예: `feat/12-region-recommend`)

💡 커밋 메시지는 `<type>: <요약>` 형식을 권장합니다. (예: `feat: 지역 추천 입력 스키마 추가`)
  `type`은 브랜치 접두사와 같은 값(feat, fix, refactor, docs, chore)에 `test`를 더해 사용합니다.

### ⑤ PR 생성 → Status: In review
1. PR 전에 로컬 검사를 통과시킵니다.
   ```bash
   uv run ruff format .
   uv run ruff check .
   uv run pytest
   ```
2. **base 브랜치를 `dev`** 로 지정해 PR을 만들고 템플릿을 작성합니다.
   - `Closes #이슈번호`를 적으면 Merge될 때 Issue가 자동으로 닫힙니다. (`dev`가 기본 브랜치이기 때문)
   - 💡 PR 제목은 Issue와 같은 접두사를 씁니다. (`[FEAT] 지역 추천 입력 스키마 추가`) Squash 커밋 메시지로 그대로 남습니다.
3. 사이드바 **Reviewers**에 리뷰어를 지정합니다.

### ⑥ 리뷰 ✅
- PR 작성자 외 **최소 1명 승인**이 필요합니다.
- 승인 후 코드가 바뀌면 **다시 승인**받아야 합니다.
- 모든 리뷰 대화(Conversation)를 **해결(Resolve)** 해야 Merge할 수 있습니다.
- 💡 리뷰어 선정: 도메인 PR은 소민(통합 담당)과 다른 도메인 담당자 1명, 공통 영역 PR은 소민.

### ⑦ Merge ✅
- 최종 Merge는 **소민**이 합니다.
- Feature 브랜치 → `dev`: **Squash and merge**
- `dev` → `main`: **Merge commit** (배포 시점)
- Rebase merge와 Auto-merge는 사용하지 않습니다.
- `main`, `dev`에는 직접 Push하지 않습니다.
- Merge 후 작업 브랜치는 삭제합니다.

### ⑧ Done 처리
- Merge되면 연결된 Issue가 닫힙니다.
- Project의 Status가 자동으로 **Done**이 되는지는 Project의 Workflows 설정(`Item closed`, `Pull request merged`)에 따라 다릅니다. 자동으로 바뀌지 않았다면 직접 **Done**으로 변경합니다.

## 3. 충돌을 줄이는 규칙

- **자기 Part 디렉터리 안에서 작업합니다.** 라우터와 Tool Registry에는 3개 도메인이 미리 등록되어 있어, 공용 파일을 수정할 필요가 거의 없습니다.
- **도메인 간 import를 금지합니다.** `app/domains/<A>`는 `app/domains/<B>`와 `app/agent`를 import하지 않습니다. 도메인 간 연계는 Agent가 담당합니다.
- **의존성 추가는 작은 PR로 분리**하고 PR 본문에 추가 이유를 적습니다.
  - `uv.lock` 충돌은 손으로 고치지 않습니다. `dev`를 반영한 뒤 `uv lock`으로 다시 생성합니다.
- **환경 변수**는 도메인별 접두사(`HOUSING_`, `POLICY_`, `CONTRACT_`)를 사용하고 `.env.example`의 자기 섹션에만 추가합니다.
- 작업이 길어지면 `dev`를 자주 반영합니다. (`git pull origin dev`)

## 4. 보안 및 개인정보

- API Key, 비밀번호, 토큰은 `.env`에만 둡니다. `.env`는 git에서 제외되어 있습니다.
- 실제 사용자 정보, 실제 계약서 원본은 코드, 테스트, 평가 데이터, Issue, PR, 로그에 올리지 않습니다.
- 로그에 사용자 입력 원문이나 OCR 결과 원문을 그대로 남기지 않습니다.
