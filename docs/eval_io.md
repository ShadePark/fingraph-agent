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
- 출처 일치(`source_ok`) 판정 기준(2026-12-22 사용자 결정, 모든 조합 동일):
  - 같은 분기 실적을 담은 잠정실적 공시를 인용했고 원문 숫자가 표와 맞으면 인정한다(1).
  - LLM이 고른 출처가 하나도 없는 문항은 `해당 없음`으로 두고 분모에서 뺀 뒤 결과표에 개수를 따로 적는다(예: `12/15 (해당 없음 5)`). FinGraph는 Key 출처 ID와 맥락 출처 ID가 모두 없는 문항이다. 지금은 `draft_v2` 10문항(Q01·Q02·Q03·Q05·Q06·Q07·Q08·Q10·Q13·Q18)이 해당하고, 이 행은 CSV에 미리 채웠다. `draft_v1` 4조합에는 없다.
  - AI 판정(2026-12-22, Codex): `eval/tags/ai_judge_codex.csv`(4조합 × 20문항, source_ok·2-hop 재판정·이유·근거 원문 구절·확신도), `ai_judge_codex_changes.csv`(재판정 1건: baseline_bedrock Q05 0 → 1), `ai_judge_codex_v2.csv`(draft_v2 20문항, 인용 유형 포함). 결과표의 출처 일치는 changes를 반영한 AI 판정 값이다. 사람 표본 확인 결과는 점수에 반영하지 않고, 태깅 CSV(`eval/tags/{name}.csv`)의 `source_ok`는 비워 둔다.
  - 사람 표본 확인(`eval/tags/human_check.csv`, 1차·2차를 별도 행으로 기록): FinGraph + Claude(`draft_v1`) 5문항. 1차는 AI 판정을 보기 전, 2차는 AI의 이유를 본 뒤 판정했다.

    | 문항 | AI source_ok (확신도) | 1차 | 2차 |
    | --- | --- | --- | --- |
    | Q01 | 0 (상) | 1 | 0 |
    | Q03 | 0 (상) | 1 | 0 |
    | Q07 | 0 (하) | 1 | 0 |
    | Q12 | 0 (하) | 1 | 0 |
    | Q13 | 0 (하) | 1 | 1 |

    AI와 일치: 1차 0/5, 2차 4/5. Q13은 의견 차이로 남겼다(AI 이유: 감사 미완료 문구가 4Q24에만 있어 4Q25로 확대할 수 없음). Q13은 다른 AI의 의견도 들었다.
  - 한계: 2차는 AI의 이유를 본 뒤의 판정이라 독립된 검증이 아니다. 표본 5건은 AI 확신도가 낮은 문항 위주(이 조합의 '하' 3건 전부 + '상' 2건)라 전체 판정 정확도를 뜻하지 않는다. `draft_v2`와 다른 조합은 사람 확인을 하지 않았다.
  - 한계: `draft_v2` 인용 검증 코드도 Codex가 만들었으므로 같은 AI가 검증 장치와 그 결과 판정을 함께 맡았다.
  - 판정용 시트: `PYTHONPATH="src;." python -m eval.review_sheet fingraph_bedrock ...` → `eval/tags/{name}_review.md`. 생성 문장, 인용 출처 원문, `draft_v2` 문장별 인용 구절, ID 없이 날짜·문서명·KG 관계로만 가리킨 출처 후보를 나란히 싣는다.

## 5.1 결과 (`draft_v1` 대표 표, 2026-12-21 측정)

수치 정확도·2-hop 자동·Verifier는 `eval/report_table.py` 출력이다. 2-hop AI 재판정과 출처 일치는 `eval/tags/ai_judge_codex*.csv` 집계다(AI 판정, 사람 확인은 FinGraph + Claude 5문항 표본만, 위 5절).

| 조합 (N=20) | 수치 정확도 | 2-hop 반영 (자동) | 2-hop 반영 (AI 재판정) | 출처 일치 (AI 판정) | Verifier 탐지/보정 |
| --- | --- | --- | --- | --- | --- |
| Baseline + Claude | 2/20 | 0/11 | 0/11 | 4/20 | 해당 없음 |
| Baseline + Qwen2.5 7B | 0/20 | 0/11 | 0/11 | 0/20 | 해당 없음 |
| FinGraph + Claude | 17/20 | 11/11 | 10/11 | 2/20 | 탐지 24 / 보정 13 |
| FinGraph + Qwen2.5 7B | 10/20 | 7/11 | 2/11 | 0/20 | 탐지 67 / 보정 20 |

| 조합 (N=18) | 수치 정확도 | 2-hop 반영 (자동) | 2-hop 반영 (AI 재판정) | 출처 일치 (AI 판정) | Verifier 탐지/보정 |
| --- | --- | --- | --- | --- | --- |
| Baseline + Claude | 2/18 | 0/10 | 0/10 | 3/18 | 해당 없음 |
| Baseline + Qwen2.5 7B | 0/18 | 0/10 | 0/10 | 0/18 | 해당 없음 |
| FinGraph + Claude | 15/18 | 10/10 | 9/10 | 2/18 | 탐지 23 / 보정 12 |
| FinGraph + Qwen2.5 7B | 9/18 | 6/10 | 2/10 | 0/18 | 탐지 60 / 보정 17 |

- 2-hop 자동은 `make-tags`가 채운 값(중간·끝 엔티티 이름이 초안에 있으면 1)이다. AI 재판정은 관계 방향·대상까지 본다. 자동 1 → 재판정 0: FinGraph + Claude Q12, FinGraph + Qwen Q02·Q04·Q08·Q12·Q20. 반대 방향 변경은 없다.
- 출처 일치(AI 판정)는 changes 1건(Baseline + Claude Q05 0 → 1)을 반영했다. 출처 일치가 1인 문항: Baseline + Claude Q05·Q06·Q07·Q10, FinGraph + Claude Q17·Q18. 네 조합 모두 `해당 없음`은 없다. 확신도는 80건 중 상 65 · 중 5 · 하 10.
- FinGraph + Claude 불일치 18건 대부분은 Key·맥락의 원인·밸류체인 설명(납품 일정, CAPEX, 고정비, 가격 회복, 공급 관계 등)이 인용한 공시 원문에 없어서다.
- FinGraph + Claude 수치 오답 3문항은 Q10·Q11·Q14다. 셋 다 실적표는 맞았고 Key 문장의 숫자가 정답 지표 밖이었다.
  - Q10: 법인세비용차감전계속사업이익 "96십억원", 전분기 대비 "233.6%".
  - Q11: 공시 원문의 전년동기 기준 매출 YoY "+17.5%", 전년동기 매출 "295,226백만원".
  - Q14: 정정 전후 QoQ "41.73%→42.67%", "185.00%→185.11%". 정답(42.7%, 185.1%)은 소수 첫째 자리라 둘째 자리 표기는 허용 오차(0.005)를 넘는다.
  - Q13·Q15는 수치는 맞았지만 Verifier 최종 경고로 끝났다(Q13 "43.60조원"·"+33.23%", Q15 "171.00조원"·"89.40조원"이 SQL 값·주입 청크에서 확인되지 않음). 수치 오답 문항(Q10·Q11·Q14)과 Verifier 경고 문항(Q13·Q14·Q15)은 다르다.

## 5.2 `draft_v2` 재측정 (FinGraph + Claude, 2026-12-22)

`draft_v2`는 `draft_v1` 평가에서 본 오류(Q20 Step의 공급 방향 오류 385a9af, 원문으로 확인되지 않은 원인 서술 da44940)를 보고 고친 뒤 **같은 20문항으로 재측정**한 결과다. 독립 시험이 아니므로 대표 표에 넣지 않는다. 실행: `python eval/run_eval.py --pipeline fingraph --provider bedrock --prompt draft_v2` → `eval/results/fingraph_bedrock_draft_v2.jsonl`(추정치 비교는 평가에서 항상 끔).

| FinGraph + Claude (N=20) | 수치 정확도 | 2-hop 반영 (자동) | 출처 일치 (AI 판정) | 재생성 합(문항) | 최종 경고 | 지운 문장(최종 초안) | "공시에서 원인 확인 불가" | 맥락 문장 | LLM이 고른 출처 없는 문항 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `draft_v1` | 17/20 | 11/11 | 일치 2 · 불일치 18 | 7 (4) | 3 | 해당 없음 | 0 | 60 | 0 |
| `draft_v2` | 20/20 | 11/11 | 일치 10 · 불일치 0 · 해당 없음 10 | 4 (3) | 1 (Q12) | 1 (Q12 맥락 2번째) | 20 | 15 | 10 |

N=18(Q06·Q20 제외)에서는 수치 `draft_v1` 15/18 → `draft_v2` 18/18, 2-hop(자동) 10/10 → 10/10, 출처 일치 `draft_v1` 일치 2 · 불일치 16 → `draft_v2` 일치 9 · 불일치 0 · 해당 없음 9.

- 출처 일치(`ai_judge_codex_v2.csv`, AI 판정): 일치 10건은 공시 표의 행을 옮긴 문장 5건(실적표 4: Q12·Q14·Q17·Q19, 안내표 1: Q04)과 공시 안내 문구 5건(잠정치 안내 Q09·Q11·Q20, 정정 사유 Q15, 감사 안내 Q16)이다. 원문과 다른 인용은 막았지만 분석 내용은 늘지 않았다. `해당 없음` 10문항(Q01·Q02·Q03·Q05·Q06·Q07·Q08·Q10·Q13·Q18)은 LLM이 고른 출처가 없다. `draft_v2`의 2-hop은 Step을 코드가 쓰므로 AI 재판정을 하지 않았다.

- 단점: 20문항 모두 Key가 "공시에서 원인 확인 불가"다. 맥락은 60 → 15문장으로 줄었다. 15문장 중 10문장은 공시 표의 행을 그대로 옮긴 것(Q04·Q12·Q14×2·Q17×3·Q19×3)이고, 나머지 5문장은 잠정치 안내 문구나 정정 공시 제목이다. UI는 표 행을 본문에서 빼 "공시 원문 인용" 접기 영역에 둔다.
- 2-hop 11/11은 모델 성과가 아니다. `draft_v2` Step은 주입된 KG 경로를 코드(`kg/step.render_step`)가 문장으로 만들고, 모델은 점검 주제만 고른다.
- 지운 문장 수는 최종 시도의 `verifier_report.errors` 중 `rule=source`, `text=key[i]/context[i]`인 항목만 센다. 중간 시도에서 지운 문장은 저장하지 않는다(탐지 5 / 보정 3).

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
