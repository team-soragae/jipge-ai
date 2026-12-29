# 계약 도메인 평가 데이터셋

## law_search.jsonl

법령 검색(`contract_search_law`)이 정답 조항을 찾는지 재는 질문 30개다.

| 필드 | 설명 |
| --- | --- |
| `question` | 세입자가 물을 만한 질문. 직접 지은 문장이며 실제 사용자 질문이 아니다 |
| `gold` | 정답 조항. 2개인 질문도 있다 |
| `evidence` | 정답으로 본 근거 문구. 조항 원문에 그대로 있다 |

- 조항 원문: `app/domains/contract/law/law_chunks.json` (출처: 국가법령정보센터)
- 질문과 정답 초안은 AI로 만들고 담당자가 원문과 대조한다.
