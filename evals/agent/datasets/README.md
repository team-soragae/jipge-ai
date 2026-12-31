# Agent 평가 데이터셋

의도 분류와 조건 추출을 재는 문장이다. 정답을 정한 방법과 채점 기준은 [Agent 평가 설계서](../../../docs/agent/agent-eval-design.md) 3~6절, 계획과 달라진 점은 13절에 있다.

## 파일

| 파일 | 문장 수 | 용도 | 만든 방법 |
| --- | --- | --- | --- |
| `intent-tune-v1.jsonl` | 18 | 프롬프트를 고칠 때 본다. 점수로 보고하지 않는다 | AI(Mistral Vibe)가 쓰고 소민이 고침 |
| `intent-compare-v1.jsonl` | 34 | 모델을 고른다 | 팀원 4명이 상황 카드를 보고 직접 씀 |
| `intent-challenge-v1.jsonl` | 1 | 두 가지로 읽히는 문장. 점수에 넣지 않고 따로 본다 | 비교셋에서 옮김 |
| `intent-excluded-v1.jsonl` | 1 | 무엇을 묻는지 정할 수 없어 뺀 문장. 평가에 쓰지 않는다 | 비교셋에서 옮김 |

- 모두 상황을 정해 두고 지어낸 문장이다. 실제 사용자 질문이 아니며 개인정보가 없다.
- 비교셋의 오답을 보고 프롬프트나 정답을 고치지 않는다. 고칠 때는 튜닝셋에 새 문장을 추가한다.

## 필드

| 필드 | 설명 |
| --- | --- |
| `id`, `text` | 문장 번호와 문장 |
| `gold_task` | 정답 Task. 해당하는 Task가 없으면 `null`. Challenge Set은 대신 `acceptable`에 가능한 답을 모두 적는다 |
| `gold_slots` | 정답 조건. `[범위, 경로, 값]`의 목록이다. 범위는 `conditions`(실제)와 `whatIf`(가정)이고, 값은 원·분·구 코드로 바꾼 뒤의 값이다 |
| `unscored` | 문장에 있지만 채점하지 않는 조건 |
| `note` | 정답을 그렇게 정한 이유 |
| `author_type`, `source` | 쓴 주체(`ai`, `human`)와 출처 |
| `level` | 튜닝셋에만 있다. `분명함` 또는 `헷갈림` |

아래는 비교셋에서 온 문장(비교, Challenge, 제외)에만 있다.

| 필드 | 설명 |
| --- | --- |
| `scenario_id`, `scenario_family` | 문장을 쓸 때 본 상황 카드의 번호와 종류 |
| `card_intent` | 카드를 만들 때 의도한 Task. **정답이 아니다** |
| `label_1`, `label_2` | 논의하기 전 두 사람의 판단. 한 사람만 본 문장은 `label_2`가 `null` |
| `status` | `확정` 또는 `제외` |
