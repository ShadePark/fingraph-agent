# 평가 입출력 형식 (SPEC 9장)

`eval/run_eval.py`(Codex 담당)는 이 문서의 형식을 그대로 따른다. 형식을 바꿔야 하면 `docs/contract_requests.md`로 요청한다.
정답셋·채점·결과표(`data/gold/`, `eval/metrics.py`, `eval/report_table.py`, `eval/baseline.py`)는 Claude 담당이다.

## 1. 실행

```bash
PYTHONPATH="src;." python eval/run_eval.py --pipeline fingraph --provider bedrock
PYTHONPATH="src;." python eval/run_eval.py --pipeline baseline --provider ollama --ids Q01,Q02
```

| 인자 | 값 | 설명 |
| --- | --- | --- |
| `--pipeline` | `fingraph` \| `baseline` | SPEC 9.2 |
| `--provider` | `bedrock` \| `ollama` | `fingraph.llm.factory.make_client(config, provider)` |
| `--ids` | `Q01,Q02,...` (생략하면 20문항 전부) | |
| `--prompt` | `draft_v1`(기본) \| `draft_v2` | FinGraph만. 기존 결과 파일은 draft_v1 재현용이고, `draft_v2`는 `{pipeline}_{model}_draft_v2.jsonl`에 따로 저장한다. 서비스 기본값은 draft_v2 |

- 2×2 = 4개 조합, 조합마다 20문항, temperature 0, 1회 실행 (SPEC 9.2).
- DB는 운영 DB(`.env`의 `POSTGRES_DB`). 초안은 `drafts`에 저장되고 결과 파일에는 `draft_id`를 남긴다.

## 2. 입력: `data/gold/eval_set.jsonl`

한 줄이 한 문항이다. run_eval은 `id`, `analyst_id`, `stock_code`, `fy`, `q`, `as_of`만 읽는다.
**`as_of`는 이 파일 값을 그대로 넘긴다** (기본값을 다시 계산하지 않는다).

```json
{"id": "Q20", "analyst_id": "memory", "stock_code": "000660", "fy": 2026, "q": 3, "as_of": "2026-10-28",
 "expected": {"revenue_bn": 104615, "op_bn": 83334, "opm_pct": 79.7, "net_ctl_bn": 39534,
              "qoq": {"revenue": "31.9%", "op": "37.6%"}, "yoy": {"revenue": "327.9%", "op": "632.1%"}},
 "reference": {"prev": {...}, "yago": {...}, "opm_pp": {"qoq": "3.3%p", "yoy": "33.1%p"}, "net": {"qoq": "-57.9%", "yoy": "213.9%"}},
 "expected_2hop": [["SK하이닉스", "COMPETES_WITH", "삼성전자", "SUPPLIES_TO", "원익IPS"], ...],
 "expected_sources": ["20261028800036", "SYN_001.md", ...],
 "sources_detail": {"cur": {"label": "3Q26P", "rcept_no": "...", "available_at": "..."}, "prev": {...}, "yago": {...}},
 "excluded": []}
```

- SPEC 9.1 필드에 세 가지를 더했다: `sources_detail`(출처 주석), `reference`(실적표의 나머지 칸 채점용), `excluded`(평가에서 뺀 항목).
- 금액은 십억원 정수, 비율은 소수 1자리, 증감은 실적표 표기 그대로("37.6%", "흑전", "미기재").

## 3. 호출할 함수

```python
from fingraph.agent.graph import run_draft            # FinGraph
from eval.baseline import run_baseline                # Baseline
from fingraph.agent.nodes import Deps

result = run_draft(deps, analyst_id, stock_code, fy, q, as_of)       # as_of: datetime.date
result = run_baseline(deps, analyst_id, stock_code, fy, q, as_of)
```

- 두 함수 모두 같은 `Deps`(DB 연결, LLM, analysts, `retrieve_chunks`, `retrieve_kg`)를 받는다. Baseline은 `retrieve_kg`를 쓰지 않는다.
- 돌려주는 dict에서 결과 파일에 쓰는 키: `draft_id`, `model_id`, `as_of`, `output_md`, `output`(FinGraph만, DraftOutput), `report`(FinGraph만, VerifierReport).
- `retrieval`·`latency_ms`는 `drafts`에 저장되므로 run_eval이 `draft_id`로 조회해 결과 줄에 옮긴다.
  `retrieval` = `{query, filings, chunks(본문 제외), kg_paths: [[s, rel, t, s, rel, t, is_synthetic]], kg_evidence: [KGPath]}`.

## 4. 출력: `eval/results/{pipeline}_{model}.jsonl`

파일 이름의 `{model}`은 `bedrock` 또는 `qwen`이다(4개 파일). 문항당 한 줄, 커밋 대상이다(SPEC 14).

```json
{"id": "Q20", "pipeline": "fingraph", "provider": "bedrock", "model_id": "us.anthropic.claude-sonnet-4-6",
 "prompt_version": "draft_v1", "as_of": "2026-10-28", "draft_id": "uuid",
 "output_json": {...} | null, "output_md": "...", "verifier_report": {...} | null,
 "retrieval": {...}, "latency_ms": 7785, "error": null, "finished_at": "2026-12-22T21:03:11+09:00"}
```

- Baseline은 `output_json`·`verifier_report`가 `null`이다. `prompt_version`은 `baseline_v1`.
- **실패**: 예외가 나면 그 문항은 `error`에 예외 종류와 메시지(비밀값·경로 없이)를 쓰고 나머지 필드는 `null`로 둔 채 다음 문항으로 간다. 채점에서는 0점이다.
- **재실행**: 결과 파일에 `error`가 `null`인 같은 `id` 줄이 있으면 건너뛴다(Qwen 야간 배치 중단 대비). `error`가 있는 줄은 다시 실행하고, 새 줄을 덧붙인다. 채점은 `id`별 마지막 줄을 쓴다.
- 응답시간은 기록만 하고 비교표에는 넣지 않는다(SPEC 9.3).

## 5. 채점과 결과표 (Claude 담당)

```bash
PYTHONPATH="src;." python -m eval.metrics make-tags fingraph_bedrock   # eval/tags/fingraph_bedrock.csv 생성
PYTHONPATH="src;." python -m eval.report_table                         # 2×2 마크다운 표
```

- `eval/tags/{pipeline}_{model}.csv`: 문항당 한 행. `number_ok`(수치 정확도, 자동 채점 값을 미리 채움), `hop2`(2-hop 반영, 자동 후보를 미리 채움), `source_ok`(출처 일치, 사람이 채움) 열을 사람이 확인·수정한다.
- 수치 정확도: 실적표 칸(전년동기·직전분기·당기 값, QoQ·YoY, OPM %p, 순이익 증감)과 핵심 요약 문장의 숫자가 모두 정답과 맞으면 1. `excluded` 항목은 채점하지 않는다.
- 2-hop 반영: `expected_2hop`이 빈 문항은 "해당 없음"으로 분모에서 뺀다(현재 초안 기준 20문항 중 11문항).
- Verifier 탐지/보정: FinGraph 결과의 `verifier_report.detected`·`corrected` 합계. Baseline은 "해당 없음".

## 6. 정답셋 작성 경위 (솔직하게 남김)

- 수치 정답은 `scripts/build_gold.py`가 SQL(`get_quarterly(as_of)`)에서 뽑고, 60개 값(20문항 × 당기·직전·전년동기)을 원문(잠정실적 공시 또는 재무 API 응답)과 원 단위로 자동 대조해 모두 일치했다. 그 뒤 사용자가 `data/gold/review.md`로 DART 원문을 보고 확인한다.
- **2-hop 정답은 KG 적재 뒤에 썼다.** SPEC 9.1은 "KG를 돌리기 전에 메모를 보고 손으로 적는다"고 정했지만, knowledge 담당이 메모 3건으로 Neo4j 적재를 먼저 커밋한 뒤(2026-12-21) 정답을 쓰게 됐다. 정답 작성자(Claude)는 메모 원문 `SYN_001.md`~`SYN_003.md`만 읽었고 추출 결과(triples.json)·Neo4j·KG 코드는 열지 않았다. 사용자 확인도 메모 원문만 보고 한다. 그래도 같은 사람이 시스템과 정답을 함께 만든 점은 평가의 한계로 README에 적는다.

## 7. 프롬프트·Verifier 튜닝에 쓴 문항 (Q06, Q20)

- 80건 실행 전 2문항 × 4조합 평가 스모크(2026-12-21)에서 Q06(원익IPS 1Q26P, 영업이익 YoY 흑전)과 Q20(SK하이닉스 3Q26P, 2-hop 2개)의 출력을 보고 다음을 고쳤다:
  Verifier 전환 규칙 오탐(e7b4f9d), KG 경로 회사명 표기(e7b4f9d), 공통 검색 질의(733654b), 공시 표 단위 선언 숫자 허용(bd83794, a41eb4e), Baseline 출력 상한(bd83794), 요약 수치를 실적표 값으로 제한하는 프롬프트 규칙(00c9fe9).
- 두 문항은 정답셋에서 빼지 않고 결과도 최종 코드로 다시 만든 것을 그대로 쓴다(사용자 결정). 대신 같은 답을 보고 고쳤으므로 `eval/report_table.py`는 20문항 표와 함께 두 문항을 뺀 18문항 표를 내고, 표 아래에 이 사실을 주석으로 단다.
- 프롬프트 파일 이름은 `draft_v1`·`baseline_v1`로 유지했다. 평가 결과가 쓰는 정확한 판은 커밋 00c9fe9 이후의 파일이다.

## 8. 한계 (평가 중 실제로 나온 사례)

Verifier(SPEC 7장)는 문장 속 **숫자·흑전/적전/적지 표기·Step 금지어·출처 ID**만 검사한다. 관계의 방향이나 누가 누구에게 공급하는지 같은 **엔티티 역할**은 검사하지 않는다. 그래서 아래 같은 오류는 Verifier를 거쳐도 남고, 사람 판정(태깅 CSV의 2-hop 반영·출처 일치, 피드백의 오류 유형 "인과비약"·"기타")으로만 걸러진다. SPEC 14가 README 한계로 적은 "Verifier는 문장 속 지표명·증감 방향 오류를 잡지 못함"과 같은 부류다.

- **사례: Q20, FinGraph + Qwen2.5 7B** (`eval/results/fingraph_qwen.jsonl`, draft_id `582e2f6d-04eb-40a3-8c23-5bad7ec5e795`, as_of 2026-10-28)
  - 주입된 KG 경로: `KR:000660 -COMPETES_WITH- KR:005930` / `KR:240810 -SUPPLIES_TO-> KR:005930` (근거 메모 SYN_002: "240810은 005930에 박막 증착 장비를 공급한다.")
  - 모델이 쓴 Step: "SK하이닉스는 삼성전자와 HBM 공급 계약을 두고 경쟁하며, **원익IPS와는 박막 증착 장비 공급 계약을 맺고 있다**."
  - 실제 관계는 원익IPS → 삼성전자 공급이다. 문장은 공급 대상을 SK하이닉스로 바꿨다.
  - Verifier 결과: `warning`, 남은 오류는 Signal의 단위 오류 "104,615억원"(십억원을 억원으로 씀) 1건뿐이다. 관계 오류는 통과했다.
- 이 유형을 줄이는 방법(구현 안 함): Step 문장의 기업 쌍과 관계 동사를 주입된 KG 경로와 대조하는 규칙. 마감 전 범위 밖이라 한계로만 기록한다.
