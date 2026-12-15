<!--
PR 제목은 커밋 형식을 따릅니다: <type>(<scope>): <subject>
예) feat(agent): 복합 요청 의존성 분석 추가
base 브랜치는 dev입니다. Squash merge 시 PR 제목이 그대로 dev의 커밋 메시지가 됩니다.
Reviewers와 Labels는 사이드바에서 설정합니다. 본문에 적지 마세요.
자세한 규칙은 CONTRIBUTING.md를 참고하세요.
-->

## 관련 Issue

<!--
같은 Repository: Closes #번호 (dev로 Merge되면 Issue가 자동으로 닫힘)
여러 PR이 필요한 Issue: 마지막 PR에서만 Closes, 나머지는 Refs #번호
다른 Repository: Refs team-soragae/<저장소>#번호
-->

- Closes #

## 관련 요구사항

<!-- 해당 없으면 "없음"으로 적어주세요. -->

- REQ-
- NFR-

## 작업 내용

-

## 설계 결정 / 변경 이유

<!-- 고려한 대안과 선택 이유를 적어주세요. Squash merge 후에도 PR에 근거가 남습니다. -->

-

## 테스트 및 검증 결과

<!--
실행한 명령과 결과를 적어주세요. 실행하지 않은 항목은 "미실행"과 사유를 적어주세요.
DB 테스트와 마이그레이션 확인은 jipge-infra의 DB가 켜져 있어야 합니다.
-->

- [ ] `uv run pytest`:
- [ ] `uv run ruff check .` / `uv run ruff format --check .`:
- [ ] 추가·수정한 테스트:
- [ ] (해당 시) `uv run pytest -m db`:
- [ ] (해당 시) `uv run alembic upgrade head` 및 `uv run alembic check`:
- [ ] (해당 시) 서버 실행 후 API 호출 결과 (`/docs` 등):
- [ ] (해당 시) AI 성능 평가: 데이터셋 / 실행 설정 / 주요 지표 (프롬프트·Tool 변경 시 변경 전후 비교)

## 영향 범위

<!-- 해당 항목을 체크하고 내용을 적어주세요. 다른 Part나 Repository와 맞물리는 변경은 영향받는 담당자의 리뷰가 필요합니다. -->

- [ ] 인터페이스 변경 (API, SSE 이벤트, 카드, 에러 응답 / jipge-docs 명세 갱신 필요)
- [ ] Tool 명세 변경 (Tool 이름, 입력, 출력 / 에이전트 담당 리뷰 필요)
- [ ] 프롬프트 변경 (변경 전후 평가 결과 첨부)
- [ ] DB 스키마 변경 (Alembic 마이그레이션 추가)
- [ ] 공통 코드 변경 (`app/core/`, `app/schemas/`, `app/db/` 등 / 소민 리뷰 필요)
- [ ] 환경 변수 추가·변경 (`.env.example` 반영, 팀원 `.env` 갱신 필요)
- [ ] 의존성 추가·변경 (`pyproject.toml`, `uv.lock` / 추가 이유와 라이선스)
- [ ] 다른 Repository 수정 필요

## 산출물 및 참고 자료

<!-- Issue의 🔴 필수 산출물을 포함했는지 확인해주세요. API 명세, 스크린샷, 평가 결과, 참고 문서 등 -->

-

## 체크리스트

- [ ] 관련 Issue를 연결했습니다.
- [ ] 최신 `dev`를 반영했습니다.
- [ ] Issue의 완료 조건을 충족했습니다.
- [ ] 정상·오류·경계값 케이스를 테스트했습니다. (외부 API·LLM 실패, 빈 결과 포함)
- [ ] CONTRIBUTING.md의 코드 규칙을 지켰습니다.
- [ ] 불필요한 코드와 디버깅 출력(`print` 등)을 제거했습니다.
- [ ] 개인정보, API Key 등 민감정보가 코드·로그·데이터·커밋에 포함되지 않았습니다. (평가 데이터는 합성·비식별 데이터만 사용)
- [ ] 필요한 문서(README 등)와 jipge-docs의 API 명세를 업데이트했습니다.

## 리뷰 요청 사항

<!-- 리뷰어가 특히 봐주었으면 하는 부분, 고민한 설계 선택 등 -->

-
