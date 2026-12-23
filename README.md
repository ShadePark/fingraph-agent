# FinGraph-Agent

OpenDART 공개 공시·재무와 지식그래프(Neo4j)·벡터 검색(pgvector)을 묶어 반도체 종목의 실적 코멘트 초안을 만들고, 초안의 모든 수치를 원천 데이터와 대조하는 리서치 보조 에이전트입니다.

![FinGraph-Agent 시연: 삼성전자 2Q26 저장된 초안 조회](docs/assets/demo.gif)

*저장된 초안을 보여주는 화면입니다(실시간 생성 장면이 아닙니다). 삼성전자 2Q26 · 종목·분기 선택 → 실적표, 10초.*

- **1분 시연 영상:** ▶ [https://youtu.be/Th6gTIeP-XM](https://youtu.be/Th6gTIeP-XM) *(저장된 초안만 보여 주는 화면, 한국어 자막: 삼성전자 2Q26 `draft_v2` 초안·실적표 → 문장별 근거의 인용 구절 강조 → Verifier "처음 쓴 문장 → 잡은 이유 → 최종 문장" → 후속 실험 `draft_v3.2`의 IR 원인 인용(서비스 미반영) → 결과 요약 · "가상" 표시는 가상 데이터)*
- **라이브 데모 URL:** *(EC2 배포 후 등록 예정 · 배포 가이드: [`docs/deploy.md`](docs/deploy.md))*

---

## 화면 (저장된 초안 조회)

> 로컬에서 실행한 실제 화면입니다(삼성전자 2Q26, 저장된 `draft_v2` 초안). 아래쪽 자막 막대와 커서는 시연 녹화 때 덧씌운 것입니다.

**실적표:** 코드가 SQL 값으로 그린 분기 실적표(단위: 십억원)와 공시 접수번호 출처, DART 원문 링크

![실적표: 2Q26P 매출액 171,500 · 영업이익 89,492 (십억원)](docs/assets/screen_01_draft_table.png)

**Verifier 결과:** 저장된 검증 기록(재생성 1회 / 최대 2회 · 총 시도 2회 · 탐지 1건 / 보정 1건)과 문장별 배지

![Verifier 결과와 문장별 근거](docs/assets/screen_02_verifier.png)

**KG 근거:** KG 2-hop 경로와 근거 메모(가상 탐방 메모 `SYN_001.md`), `가상` 배지

![KG 2-hop 경로와 가상 배지](docs/assets/screen_03_evidence.png)

---

## 아키텍처

```mermaid
flowchart LR
  subgraph Ingest["1. 수집 · 적재"]
    DART["OpenDART 공시 · 재무"]
    MEMO["컨콜 · 가상 탐방 메모 (SYN_)"]
  end

  subgraph Store["2. 저장소 (as_of 필터 적용)"]
    PG[("PostgreSQL 16 + pgvector\n(financials · chunks · drafts · feedback_logs · call_quota)")]
    NEO[("Neo4j Aura\n(2-hop 밸류체인 KG)")]
  end

  subgraph Agent["3. LangGraph 파이프라인"]
    LP["load_profile\n(analysts/*.yaml)"]
    FF["fetch_financials\n(SQL get_quarterly)"]
    RET["retrieve_kg · retrieve_chunks\n(source_date / doc_date <= as_of)"]
    DRAFT["draft\n(Bedrock / Qwen2.5 7B)"]
    VER["verify\n(수치 · 전환 · 금지어 · 출처)"]
    REN["render · save\n(SQL 실적표 조립 · drafts.retrieval 저장)"]
  end

  subgraph Service["4. 서비스 · 검수"]
    API["FastAPI\n(/drafts · /evidence · /feedback · /health)"]
    UI["Streamlit UI\n(종목 선택 · 실시간 생성 · Verifier · 근거 패널)"]
  end

  DART --> PG
  MEMO --> PG
  MEMO --> NEO
  PG --> FF
  PG --> RET
  NEO --> RET
  LP --> FF --> RET --> DRAFT --> VER
  VER -->|"오류 시 재생성 (최대 2회)"| DRAFT
  VER -->|"통과 또는 경고 종료"| REN
  REN --> PG
  PG --> API
  API <-->|"HTTP (X-Access-Code · daily_cap)"| UI
```

---

## 2×2 평가 결과 (`draft_v1`, 2026-12-21 측정)

동일 평가 문항(`N=20`, 반도체 5종목 × 최근 4개 분기)에 대해 `Baseline`(pgvector 단독)과 `FinGraph`(SQL + KG + pgvector + Verifier)를 2개 모델로 비교했습니다. 대표 결과는 `draft_v1` 프롬프트이며, `python eval/run_eval.py`(기본 `--prompt draft_v1`)로 재현됩니다.

| 조합 (N=20) | 수치 정확도 | 2-hop 반영 (자동) | 2-hop 반영 (AI 재판정) | 출처 일치 (AI 판정) | Verifier 탐지/보정 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| Baseline + Claude (Bedrock) | 2/20 | 0/11 | 0/11 | 4/20 | 해당 없음 |
| Baseline + Qwen2.5 7B | 0/20 | 0/11 | 0/11 | 0/20 | 해당 없음 |
| FinGraph + Claude (Bedrock) | 17/20 | 11/11 | 10/11 | 2/20 | 탐지 24 / 보정 13 |
| FinGraph + Qwen2.5 7B | 10/20 | 7/11 | 2/11 | 0/20 | 탐지 67 / 보정 20 |

| 조합 (N=18, 튜닝 문항 Q06·Q20 제외) | 수치 정확도 | 2-hop 반영 (자동) | 2-hop 반영 (AI 재판정) | 출처 일치 (AI 판정) | Verifier 탐지/보정 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| Baseline + Claude (Bedrock) | 2/18 | 0/10 | 0/10 | 3/18 | 해당 없음 |
| Baseline + Qwen2.5 7B | 0/18 | 0/10 | 0/10 | 0/18 | 해당 없음 |
| FinGraph + Claude (Bedrock) | 15/18 | 10/10 | 9/10 | 2/18 | 탐지 23 / 보정 12 |
| FinGraph + Qwen2.5 7B | 9/18 | 6/10 | 2/10 | 0/18 | 탐지 60 / 보정 17 |

- **수치 정확도:** 실적표 전체 칸과 핵심 요약 문장의 숫자가 모두 정답과 맞아야 1입니다(엄격 채점). FinGraph + Claude의 오답 3문항(Q10·Q11·Q14)은 실적표가 아니라 Key 문장에서 났습니다. 공시 원문에 있는 다른 숫자(법인세차감전이익, 공시 원문의 전년동기 매출, 정정 전후 증감률 소수 둘째 자리)를 인용했고, 이 값이 평가 대상 지표에 없어 오답으로 셌습니다.
- **2-hop 반영:** 정답 경로가 있는 11문항만 분모로 셉니다. "자동"은 중간·끝 엔티티 이름이 초안에 있으면 1입니다. "AI 재판정"은 관계의 방향과 대상까지 맞는지 다시 본 값입니다. 자동 1 → 재판정 0으로 바뀐 문항은 FinGraph + Claude Q12, FinGraph + Qwen Q02·Q04·Q08·Q12·Q20입니다.
- **출처 일치 (AI 판정):** 인용한 출처 원문이 문장을 뒷받침하는지 AI(Codex)가 판정했습니다(`eval/tags/ai_judge_codex.csv`, 80건). 이후 재판정 1건(Baseline + Claude Q05 0 → 1, 날짜로만 인용된 공시가 검토 시트에서 빠져 있었음, `eval/tags/ai_judge_codex_changes.csv`)을 반영한 값입니다. 네 조합 모두 `해당 없음` 문항은 없습니다. 판정 확신도는 80건 중 상 65, 중 5, 하 10입니다. 점수는 AI 판정 그대로입니다. **사람 표본 확인:** FinGraph + Claude(`draft_v1`) 5문항(Q01·Q03·Q07·Q12·Q13)을 사람이 확인했습니다. 1차(AI 판정을 보기 전)에는 AI와 0/5 일치, 2차(AI의 이유를 본 뒤)에는 4/5 일치했습니다. Q13은 사람 1, AI 0으로 의견 차이를 남겼습니다(`eval/tags/human_check.csv`). 기준은 [`docs/eval_io.md`](docs/eval_io.md) 5절에 적었습니다.
- **FinGraph + Claude의 출처 일치(2/20)가 Baseline + Claude(4/20)보다 낮습니다.** 불일치 18건 대부분은 Key·맥락에 쓴 원인·밸류체인 설명(납품 일정, CAPEX, 고정비, 가격 회복, 공급 관계 등)이 인용한 공시 원문에 없었기 때문입니다. 숫자가 맞아도 인용 원문이 문장을 뒷받침하지 않으면 0입니다.
- **Verifier 탐지/보정:** 모든 시도에서 잡은 오류 수 합 / 앞선 시도에 있었고 마지막 시도에 없어진 오류 수입니다.

### `draft_v2`: 오류를 보고 고친 뒤 같은 문항으로 재측정 (FinGraph + Claude)

`draft_v2`는 위 평가에서 본 오류(Q20 Step의 공급 방향 오류, 원문으로 확인되지 않은 원인 서술)를 보고 고친 프롬프트입니다. Key·맥락 문장마다 원문 인용 구절을 받아 코드가 대조하고, 통과하지 못한 문장은 지웁니다. **같은 20문항을 보고 고쳤으므로 독립된 시험 결과가 아니며**, 대표 표는 `draft_v1`로 둡니다. 서비스 기본값은 `draft_v2`입니다.

| FinGraph + Claude (N=20) | 수치 정확도 | 2-hop 반영 (자동) | 출처 일치 (AI 판정) | 재생성(문항) | 최종 경고 | 지운 문장(최종 초안) | "공시에서 원인 확인 불가" | 맥락 문장 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `draft_v1` | 17/20 | 11/11 | 일치 2 · 불일치 18 | 7회 (4) | 3 | 해당 없음 | 0 | 60 |
| `draft_v2` | 20/20 | 11/11 | 일치 10 · 불일치 0 · 해당 없음 10 | 4회 (3) | 1 | 1 | 20/20 | 15 |

- **수치는 좋아졌지만 내용은 크게 줄었습니다.** 20문항 모두 Key가 "공시에서 원인 확인 불가"입니다. Key에는 당기 실적 공시 본문에서 원인을 명시한 문장의 인용만 허용하는데, 20문항 모두 그런 문장이 검증을 통과하지 못했습니다.
- 맥락 문장은 60 → 15문장으로 줄었습니다. 15문장 중 10문장은 공시 표의 행을 그대로 옮긴 것이고(화면에서는 "공시 원문 인용"에 접어 둠), 나머지 5문장도 "잠정치로서 확정치와 다를 수 있음" 같은 공시 안내 문구나 정정 공시 제목입니다. 10문항은 LLM이 고른 출처가 하나도 없습니다.
- **출처 일치는 불일치가 0건이 됐지만 분석 내용은 늘지 않았습니다.** 일치 10건은 공시 표의 행을 옮긴 문장 5건(실적표 4, 안내표 1)과 공시 안내 문구 5건(잠정치 안내 3, 정정 사유 1, 감사 안내 1)입니다. 원문과 다른 인용은 막았지만, 원인이나 밸류체인 분석 문장은 남지 않았습니다. 나머지 10문항은 LLM이 고른 출처가 없어 `해당 없음`으로 분모에서 뺐습니다(`eval/tags/ai_judge_codex_v2.csv`, AI 판정, `draft_v2`는 사람 표본 확인 없음). N=18에서는 일치 9 · 불일치 0 · 해당 없음 9입니다.
- 2-hop 11/11은 모델 성과로 보기 어렵습니다. `draft_v2`의 Step은 주입된 KG 경로를 코드가 문장으로 바꾸고, 모델은 "○○ 확인 필요"의 점검 주제만 고릅니다. 그래서 `draft_v2`의 2-hop은 AI 재판정을 하지 않았습니다.
- 지운 문장 수는 최종 초안 기준입니다. 중간 시도에서 지운 문장은 저장하지 않아 세지 못했습니다(Verifier 탐지 5 / 보정 3).
- 결과 파일: `eval/results/fingraph_bedrock_draft_v2.jsonl` (`python eval/run_eval.py --pipeline fingraph --provider bedrock --prompt draft_v2`, 추정치 비교는 평가에서 항상 끔).

### 후속 실험 (서비스 미반영)
- [`feat/draft-v3`](https://github.com/ShadePark/fingraph-agent/tree/feat/draft-v3) 브랜치(main 미병합)에서 당분기 회사 IR 자료의 원인 문장을 원문 그대로 Key에 인용하는 `draft_v3.2`를 같은 20문항과, 규칙 고정 뒤 처음 쓴 2024년 분기(holdout 4문항)로 1회씩 실험했습니다. 같은 20문항을 보고 고친 실험이라 독립 시험이 아니며, 서비스 기본값은 `draft_v2` 그대로입니다.
- 수치 정확도 20/20을 유지했고, 원인을 쓴 11건 모두 원문에 없는 원인은 없었습니다. 작성자 직접 판정 원인 맞음은 IR 자료가 있는 8문항 중 6/8(Q14 사업부 표시 누락, Q17 연간 설명 혼동), 2024 holdout 2/4(H2402 기간 불일치, H2403 원인 미기재)입니다.
- 원인을 쓰지 못한 나머지 12문항(한미반도체·원익IPS·동진쎄미켐)은 기준일 안에 원인 설명이 있는 공식 IR 자료를 확보하지 못했습니다. 상세 결과와 한계: [`docs/draft_v3_2_results.md`](https://github.com/ShadePark/fingraph-agent/blob/feat/draft-v3/docs/draft_v3_2_results.md)

### 평가 범위 및 테스트 데이터 메모
- **평가 범위:** 한미반도체(`042700`)는 잠정실적 공시에 지배순이익 행이 없어 평가 문항에서 순이익을 제외합니다(4분기 잠정실적이 모두 있는 장비 후보 제약). 한미반도체 `1Q26`은 잠정실적과 분기보고서가 같은 날(`2026-05-15`) 접수돼 `as_of` 기본값에서 확정값이 나오며, 이 문항도 매출·영업이익만 평가합니다.
- **2-hop 정답셋:** KG 적재가 먼저 커밋된 뒤 메모 원문(가상 메모 3건)만 보고 손으로 작성했습니다(추출 결과·KG 미참조). 시스템과 정답을 같은 팀이 만든 점은 평가의 한계입니다([`docs/eval_io.md`](docs/eval_io.md) 6절).
- **테스트 데이터:** `tests/fixtures/`는 OpenDART 공개 공시 원문(잠정실적 HTML)과 API 응답(재무 JSON, 손익 행)을 그대로 사용합니다.

---

## 실행 방법

### 1. 로컬 실행 (개발 · 시연)

#### Windows (Git Bash 기준)
```bash
cp .env.example .env                     # 값은 직접 채운다. .env는 커밋하지 않는다
docker compose up -d --build             # postgres(pgvector), ollama(bge-m3), api(:8000)
PYTHONPATH=src python -m fingraph.ingest.dart_ingest --from-year 2024 --end 2026-12-21   # DART 적재

# Streamlit용 FastAPI는 8011로 따로 띄운다 (Docker api가 8000을 쓰고, Docker 이미지에는 mock 초안 파일이 없다)
PYTHONPATH=src python -m uvicorn api.main:app --port 8011

# Windows에서는 PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python이 필요하다
API_BASE_URL=http://localhost:8011 PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python PYTHONPATH="src;." \
  python -m streamlit run ui/app.py
```

#### Windows (PowerShell · `.venv` 기준)
```powershell
# 터미널 1: FastAPI (기본은 실제 LangGraph 파이프라인, mock 확인 시에만 $env:USE_MOCK="true" 추가)
.venv\Scripts\python -m uvicorn api.main:app --host 127.0.0.1 --port 8011 --reload

# 터미널 2: Streamlit
$env:PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION="python"
$env:API_BASE_URL="http://127.0.0.1:8011"
.venv\Scripts\python -m streamlit run ui/app.py
```

#### 테스트 실행
```powershell
.venv\Scripts\python -m pytest                   # 단위 테스트 (네트워크·DB·Bedrock 없음)
.venv\Scripts\python -m pytest -m integration    # 통합 테스트 (fingraph_test DB 전용)
```

### 2. EC2 운영 배포 (Ubuntu `t3.medium` · 임베딩 Ollama `bge-m3` + 생성 Bedrock + Neo4j Aura)

EC2에서는 질의 임베딩용 Ollama(`bge-m3`만 수신, Qwen은 받지 않음)와 Amazon Bedrock(초안 생성)을 함께 사용하며, AWS 자격증명은 `.env`가 아닌 **EC2 IAM 역할(IMDSv2 hop limit = 2)**로 받습니다. 외부는 포트 `80`(Streamlit `80:8501`)만 공개합니다.

```bash
# 1) 초기 설치 (Docker Engine · Compose · AWS CLI v2(PGP 검증) · 4GB 스왑)
bash deploy/ec2_bootstrap.sh

# 2) 운영 .env 작성 (AWS 액세스 키 미기재, DEMO_ACCESS_CODE·AWS_REGION·Neo4j Aura·DB 값 입력)
cp deploy/env.prod.example .env && chmod 600 .env

# 3) 운영 override로 기동 (postgres · ollama(bge-m3) · api · ui 실행)
docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d --build

# 4) 내부 헬스체크 확인 (db: ok, ollama: ok)
curl -s http://127.0.0.1:8000/health
```

보안그룹, S3 초안 백업 크론, AWS Budgets 알림, 미사용 시 인스턴스 중지(Stop) 및 예상 월 비용은 [`docs/deploy.md`](docs/deploy.md)에 상세히 정리되어 있습니다.

---

## 설계 원칙과 한계

### 설계 원칙
> **AI는 추정치·투자의견을 쓰지 않고, 확정 수치 정리와 근거 대조만 맡는다.**

- **수치 무결성:** DB 저장과 증감률·영업이익률 계산은 원 단위 정수로 수행하고, 십억원 변환·반올림과 실적표 렌더링은 코드가 한 번만 처리합니다.
- **시점 정합성(`as_of`):** 재무(`available_at`), 청크(`doc_date`), KG 관계(`source_date`), 근거 조회(`/evidence`) 모두 기준일 이하 자료만 허용해 미래 정보 참조를 차단합니다.
- **전환·표기 규칙:** 기준값 또는 당기 값이 0 이하이면 `%` 대신 `흑전 · 적전 · 적지`로 분기하며, 연결(`CFS`)과 별도(`OFS`)를 섞지 않습니다.
- **투명한 출처와 운영 안전장치:** 가상 탐방 메모(`SYN_`)에는 UI와 출처에 `"가상"` 배지를 강제하고, 실시간 생성은 `DEMO_ACCESS_CODE`와 `demo.daily_cap: 20`(`call_quota`)으로 제한합니다.

### 현재 한계
- 출처 일치와 2-hop 재판정은 **AI(Codex) 판정**입니다. `draft_v2`의 문장별 인용 검증 코드도 Codex가 만들었으므로, 같은 AI가 검증 장치를 만들고 그 결과를 판정했습니다. 사람 확인은 FinGraph + Claude(`draft_v1`) 5문항 표본뿐입니다. 2차 확인은 AI의 이유를 본 뒤 한 것이라 독립된 검증이 아닙니다. 표본도 AI 확신도가 낮은 문항 위주(하 3건, 상 2건)라 전체 판정 정확도를 뜻하지 않습니다. 1차에서는 5건 모두 AI와 판정이 달랐습니다. Q13은 다른 AI의 의견도 들었지만 의견 차이로 남겼습니다. 수치·2-hop 정답셋도 시스템을 만든 쪽이 작성했습니다.
- 실적 원인 설명 검색 진단: 평가 20문항을 원인 설명 기준으로 보면 검색 성공 0, 검색 누락 5, 자료 부족 15문항입니다. 문서를 읽고 분류한 결과이며 현재 DB 기준입니다. 자료 부족의 배경으로 정기보고서 55건 중 본문을 적재한 문서가 1건뿐인 점을 들었습니다([`docs/retrieval_diagnosis.md`](docs/retrieval_diagnosis.md)).
- 탐방 메모는 공개 정보 기반으로 직접 작성한 가상 메모(`SYN_`)를 포함하며, 화면에 `"가상"` 배지로 구분합니다.
- 유료 컨센서스(FnGuide·Bloomberg)와 목표주가·투자의견은 1차 프로토타입 범위에서 제외했습니다. 추정치는 모델이 만들지 않습니다. 예외로 애널리스트가 입력한 CSV 추정치와 실적을 코드가 비교하는 기능만 있으며(SPEC §10), 기본은 꺼져 있고(`FINGRAPH_ESTIMATES_ENABLED=true`일 때만 켬) 평가에서는 항상 끕니다. 저장소의 추정치는 가상 데이터(`SYN_`)라 화면과 초안에 "가상 추정치"로 표시합니다.
- Verifier는 수치 값·전환 표기·금지어·출처 ID 존재를 대조하지만, 문장 속 지표명 혼동이나 증감 방향 표현 오류까지는 완전히 잡지 못합니다.
- 정정공시 전체 이력 보존 및 실시간 공시 모니터링·Webhook은 향후 확장 범위입니다.
- 화면의 문장별 근거에서 `draft_v2` 초안은 Key·맥락 문장이 인용한 구절을 원문 안에 강조해 보여 줍니다(근거 API `quotes`, 원문 청크가 기준일 이내일 때만). `draft_v1` 초안은 인용 구절을 저장하지 않아 문서(출처 ID) 단위로만 연결됩니다.
- Verifier 시도별 기록(`verifier_report.attempt_errors`: 유형·위치·해당 문장·사유)과 인용 검증에서 지운 문장(`retrieval.removed_sentences`)은 이 기능 이후 생성한 초안부터 저장됩니다. 화면은 "처음 쓴 문장 → 잡은 이유 → 최종 문장"으로 보여 주되, 최종 문장은 1:1로 대응할 때만 잇고 지운 문장은 "근거를 찾지 못해 제외"로 구분합니다. 이전에 저장된 초안과 평가 결과(v1 40건·v2 20건)에는 마지막 시도 오류만 있어, 앞선 시도의 오류는 건수만 보입니다.

---

© 2026 ShadePark. All rights reserved. 본 저장소는 채용 평가 및 열람 목적에 한해 공개되며, 사전 허가 없는 복제·재배포·상업적 이용 및 AI 모델 학습 목적의 수집을 금지합니다. 단, 제3자 출처 및 라이선스가 표기된 파일은 해당 라이선스를 따릅니다.
