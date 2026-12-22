# FinGraph-Agent 구현 스펙 (Claude Code용)

리서치 정형 보고서(실적 코멘트) 초안 자동화 Agent. 공시·재무·탐방 메모를 지식그래프로 묶어 초안을 만들고, 초안의 모든 수치를 원천 데이터와 대조한다.

- 제출 마감: 2026-12-23(수) 17:00. 코드는 12-22(화) 밤에 멈추고 그 자리에서 로컬 화면으로 시연 영상을 녹화한다. 23일 오전은 배포·PDF에만 쓴다.
- 이 문서를 저장소 루트에 `SPEC.md`로 두고 작업한다.

---

## 0. Claude Code에 처음 보낼 메시지

```
저장소 루트의 SPEC.md를 끝까지 읽고 Phase 0부터 순서대로 진행해줘.
- 각 Phase 시작 전에 할 일을 3줄로 요약하고, 끝나면 테스트를 실행해 결과를 보여준 뒤 커밋해줘.
- 외부 API(OpenDART, Bedrock, Ollama)는 코드를 짜기 전에 실제 응답을 한 번 찍어 필드명을 확인해줘. 추측으로 필드명을 쓰지 마.
- 데이터나 수치를 지어내지 마. 값이 없으면 "미기재"로 두고 나에게 알려줘.
- 10장 "하지 말 것"을 지켜줘.
```

---

## 1. 범위

| 구분 | 내용 |
| --- | --- |
| 구현 | 실적 코멘트 초안 1종, 수치 Verifier(재생성 최대 2회), 검수·피드백 로그, 애널리스트 설정 YAML, KG + RAG 검색, 2×2 평가, FastAPI, Streamlit, EC2 배포 |
| 향후 확장(구현 안 함) | 데일리 초안 템플릿, 컨센서스 연동, 추정치·목표주가·투자의견(애널리스트 CSV 추정치 비교만 10장 예외), 차트 이미지·PDF 레이아웃 내보내기, 실시간 공시 모니터링·Webhook 발송, 반도체 외 섹터 확장, 유료 컨센서스(FnGuide·Bloomberg) 수집. 면접에서 물으면 "1차 프로토타입 범위에서 의도적으로 제외했고, 이런 구조로 붙일 수 있다"로 답한다 |
| 대상 | 반도체 5개 종목 × 최근 4개 분기 = 평가 20문항. 종목은 Phase 0의 잠정실적 확인 결과로 확정 |
| 데이터 | OpenDART 공개 공시, 공개 컨퍼런스콜 자료, 직접 쓴 가상 탐방 메모(가상임을 표시) |

---

## 2. 기술 스택

- Python 3.11, LangGraph, FastAPI, Streamlit, Pydantic v2
- PostgreSQL 16 + pgvector (Docker 이미지 `pgvector/pgvector:pg16`)
- Neo4j Aura Free (openCypher, 공식 `neo4j` 파이썬 드라이버)
- LLM: Amazon Bedrock(Claude, 막히면 Amazon Nova) + 로컬 Ollama `qwen2.5:7b`
- 임베딩: Ollama `bge-m3` (dense 1024차원), 모든 조합에서 동일하게 사용
- 배포: AWS EC2 t3.medium(4GB) + 스왑 4GB, S3, Docker Compose

---

## 3. 디렉토리 구조

```
fingraph-agent/
├── SPEC.md
├── README.md
├── .env.example                # 비밀값 키 이름만. 실제 .env는 커밋 금지
├── docker-compose.yml          # api, ui, postgres, ollama(bge-m3 전용)
├── configs/
│   ├── app.yaml                # 모델, 임계값, 데모 상한
│   ├── ontology.yaml           # 클래스·관계 정의
│   ├── entities.yaml           # 엔티티 정규 키와 별칭 사전
│   └── analysts/               # 커버 종목, 초점 KPI, 문체, 면책 문구, 금지어
│       ├── memory.yaml         # 메모리 2종(삼성전자·SK하이닉스)
│       └── equipment.yaml      # 소부장 3종(Phase 0 결과로 확정)
├── data/
│   ├── raw/                    # gitignore. DART 원문 캐시
│   ├── memos/                  # 탐방·컨콜 메모. 가상 메모는 SYN_ 접두사
│   └── gold/eval_set.jsonl     # 정답셋 20문항
├── src/fingraph/
│   ├── config.py
│   ├── schemas.py              # Pydantic 출력 스키마
│   ├── llm/        base.py  bedrock.py  ollama.py  factory.py
│   ├── embed/      ollama_embed.py
│   ├── ingest/     dart_client.py  financials.py  prelim_parser.py  chunker.py  memos.py
│   ├── db/         schema.sql  repo.py
│   ├── kg/         extract.py  load.py  query.py  heartbeat.py
│   ├── agent/      state.py  graph.py  nodes.py  prompts/   # 프롬프트 파일명에 버전 포함 (draft_v1.md)
│   ├── verify/     numbers.py  whitelist.py  rules.py
│   └── render/     report.py   # 실적표는 LLM이 아니라 코드가 SQL 값으로 그린다
├── api/main.py
├── ui/app.py
├── eval/           run_eval.py  baseline.py  metrics.py  report_table.py
├── scripts/        preflight_bedrock.py  check_prelim.py  time_local_llm.py  build_cache.py
├── docs/
│   ├── troubleshooting.md      # 실제로 부딪혀 고친 문제 기록 (문제·원인·해결·결과)
│   └── assets/                 # demo.gif(10초), architecture.png — README 첫 화면용
└── tests/
```

---

## 4. 데이터 수집과 정형 처리

### 4.1 OpenDART
- `corpCode.xml`로 종목코드 → `corp_code` 매핑.
- 공시 목록: `list.json`. 잠정실적은 `pblntf_ty=I`(거래소공시), `pblntf_detail_ty=I002`(공정공시)로 조회하고 `report_nm`에 "(잠정)실적"이 들어간 건을 고른다.
- 확정 재무: `fnlttSinglAcntAll.json`. 보고서 코드는 1분기 11013, 반기 11012, 3분기 11014, 사업보고서 11011.
- 재무 기준은 연결(`fs_div=CFS`)로 고정한다. 4분기 차감 등 계산에서 연결과 별도가 섞이면 안 된다. 연결재무제표를 작성하지 않는 종목만 별도(`OFS`)를 쓰고, `financials.basis` 컬럼과 출력의 출처 줄에 "별도 기준"으로 표시한다.
- 원문: `document.xml`(ZIP). 잠정실적 본문 수치는 여기서 파싱한다.
- 잠정실적·분기·사업보고서의 실적 공시 본문 텍스트도 `chunker.py`로 `chunks`(`source_type='dart'`, `doc_date`=접수일)에 반드시 적재한다. Baseline(9.2)은 이 청크에서만 공시 수치를 찾을 수 있다.
- 응답 필드(당기 3개월 값과 누적 값 등)는 실제 응답을 찍어 확인한 뒤 매핑한다.

### 4.2 분기 값 규칙
- 4분기 단독 = 사업보고서 연간 − 3분기 누적.
- 잠정실적 파서는 1~2개 양식만 지원한다. 파싱 실패 시 확정 분기 재무 API 값으로 대체하고 `status='F'`로 저장한다.
- 데모 기본 종목은 잠정실적 파싱에 성공한 종목으로 고정한다.

### 4.3 단위 규칙 (중요)
- DB에는 원 단위 정수로 저장한다. 공시 단위(백만원·억원 등)는 수집 시 원으로 한 번만 변환한다.
- 표시용 십억원 변환과 반올림은 `get_quarterly` 조회 결과에서 한 번만 한다(4.5).
- 영업이익률과 증감률은 반올림 전 원 단위 값으로 계산한다.
- Verifier도 같은 반올림 규칙으로 비교한다.

### 4.4 증감률 규칙 (흑자·적자 전환)
| 기준값(전기) | 당기 | 표기 |
| --- | --- | --- |
| > 0 | > 0 | 증감률 % |
| ≤ 0 | > 0 | 흑전 |
| > 0 | ≤ 0 | 적전 |
| ≤ 0 | ≤ 0 | 적지 |

네 행은 서로 겹치지 않는다. 구현은 (전기 부호, 당기 부호) 두 조건을 함께 보고 분기하며, `if prev > 0:` 하나로 먼저 증감률을 반환하지 않는다.

영업이익률 변화는 %p로 표기한다. 값이 없으면 "미기재"로 표기한다(N/A 쓰지 않음).

### 4.5 PostgreSQL 스키마 (초안, 구현 시 보완)

```sql
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE companies (
  corp_code   CHAR(8) PRIMARY KEY,
  stock_code  CHAR(6) UNIQUE NOT NULL,
  name        TEXT NOT NULL,
  sector      TEXT
);

CREATE TABLE disclosures (
  rcept_no   CHAR(14) PRIMARY KEY,
  corp_code  CHAR(8) REFERENCES companies,
  report_nm  TEXT NOT NULL,
  rcept_dt   DATE NOT NULL,
  kind       TEXT CHECK (kind IN ('prelim','quarterly','annual'))
);

CREATE TABLE financials (
  corp_code      CHAR(8) REFERENCES companies,
  fiscal_year    INT,
  quarter        INT CHECK (quarter BETWEEN 1 AND 4),
  status         CHAR(1) CHECK (status IN ('P','F')),   -- P=잠정, F=확정
  basis          CHAR(3) NOT NULL DEFAULT 'CFS' CHECK (basis IN ('CFS','OFS')),
  available_at   DATE NOT NULL,    -- 이 수치가 공개된 날(공시 접수일). as_of 필터에 사용
  revenue        BIGINT,           -- 원 단위, 3개월 값
  op_income      BIGINT,
  net_income_ctl BIGINT,           -- 지배주주 순이익. 없으면 NULL → "미기재"
  rcept_no       CHAR(14) REFERENCES disclosures,
  PRIMARY KEY (corp_code, fiscal_year, quarter, status)
);
-- 정적 뷰(v_quarterly)는 쓰지 않는다. as_of를 파라미터로 받아야 하므로
-- repo.py의 파라미터 쿼리 get_quarterly(corp_code, as_of)로 구현한다(아래 설명).

CREATE TABLE chunks (
  chunk_id     BIGSERIAL PRIMARY KEY,
  doc_id       TEXT NOT NULL,          -- rcept_no 또는 메모 파일명
  source_type  TEXT CHECK (source_type IN ('dart','concall','memo')),
  doc_name     TEXT,
  doc_date     DATE NOT NULL,          -- as_of 필터에 사용. 날짜 없는 문서는 적재하지 않는다
  corp_code    CHAR(8),
  text         TEXT NOT NULL,
  is_synthetic BOOLEAN DEFAULT FALSE,
  embedding    VECTOR(1024)
);

CREATE TABLE drafts (
  draft_id    UUID PRIMARY KEY,
  analyst_id  TEXT NOT NULL,          -- configs/analysts/*.yaml의 analyst_id
  corp_code   CHAR(8), fiscal_year INT, quarter INT,
  pipeline    TEXT CHECK (pipeline IN ('baseline','fingraph')),
  model_id    TEXT NOT NULL,
  prompt_version TEXT NOT NULL,       -- 예: draft_v1
  as_of       DATE NOT NULL,
  output_json JSONB, output_md TEXT,
  attempts    INT, verifier_report JSONB,
  latency_ms  INT, created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE feedback_logs (
  id            BIGSERIAL PRIMARY KEY,
  draft_id      UUID REFERENCES drafts,
  model_id      TEXT NOT NULL,        -- 감사 추적: 어떤 모델의 초안이었는지
  prompt_version TEXT NOT NULL,       -- 감사 추적: 어떤 프롬프트 버전이었는지
  is_approved   BOOLEAN,
  error_type    TEXT CHECK (error_type IN ('수치오류','출처누락','인과비약','기타')),
  analyst_edit  TEXT,
  created_at    TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE call_quota (day DATE PRIMARY KEY, count INT NOT NULL DEFAULT 0);
```

**분기 실적 조회 `repo.get_quarterly(corp_code, as_of)`** (정적 뷰 대신 파라미터 쿼리. 같은 분기에 잠정 P와 확정 F 행이 공존할 수 있어서다)

아래 순서를 지킨다.
1. `available_at <= as_of` 필터를 먼저 건다(as_of 시점에 공개된 행만 남김).
2. 분기당 1건만 고른다. 둘 다 남아 있으면 F를 우선한다.
3. 남은 행으로 십억원 변환, OPM, QoQ/YoY(4.4 규칙)를 계산한다.

```sql
WITH avail AS (
  SELECT DISTINCT ON (fiscal_year, quarter) *
  FROM financials
  WHERE corp_code = %(corp_code)s AND available_at <= %(as_of)s
  ORDER BY fiscal_year, quarter, (status = 'F') DESC, available_at DESC
)
SELECT * FROM avail ORDER BY fiscal_year, quarter;
-- QoQ/YoY와 흑전·적전·적지 판정은 이 결과를 받아 파이썬(4.4 규칙 함수)에서 원 단위 값으로 계산한다.
```

**pgvector 검색**: chunks는 수백 건 수준이므로 IVFFlat·HNSW 같은 근사 인덱스를 만들지 않고 exact search(순차 스캔 `ORDER BY embedding <=> %(q)s`)를 쓴다. 근사 인덱스는 `WHERE doc_date <= as_of` 필터와 겹치면 결과가 누락될 수 있다.

### 4.6 시점 정합성 (as_of, 미래 정보 참조 차단)
- 모든 초안 생성은 `as_of` 날짜를 받는다. 기본값은 해당 분기 실적 공시 접수일(잠정이면 잠정실적 공시일)이다.
- 재무: `available_at <= as_of`인 행만 쓴다.
- pgvector 검색: `doc_date <= as_of` 조건을 SQL에 넣는다(검색 후 거르지 않고 쿼리 단계에서 막는다).
- Neo4j: 관계의 `source_date <= as_of`인 것만 탐색한다.
- 2분기 코멘트에 3분기 컨콜 내용이 들어가면 치명적 결함이다. 테스트로 막는다(14장).

---

## 5. 지식그래프 (Neo4j)

- 클래스: `Company`, `Product`, `Process`, `Customer`, `Event`
- 관계: `SUPPLIES_TO`, `COMPETES_WITH`, `AFFECTS`
- 모든 관계 속성: `source_doc`, `source_date`, `evidence`(짧은 근거 문장), `is_synthetic`
- 엔티티 표기 통일: MERGE 키는 이름 문자열이 아니라 정규 키(`canonical_id`)다.
  - 상장사는 종목코드(예: `KR:000660`), 그 외는 `EXT:NVIDIA`처럼 정한다.
  - 별칭은 `configs/entities.yaml`에 둔다(예: SK하이닉스, SK 하이닉스, 하이닉스, SK hynix → `KR:000660`). 노드에는 `aliases` 속성으로 저장한다.
  - 추출된 이름은 적재 전에 공백·대소문자를 정규화하고 별칭 사전으로 변환한다. 사전에 없는 이름은 적재하지 않고 검토 목록으로 보낸다.
- 추출: 메모·컨콜 자료에서 LLM으로 트리플을 뽑아 JSON으로 저장하고, 사람이 확인한 뒤 적재한다.
- 적재는 `MERGE`만 쓴다. 몇 번 다시 돌려도 결과가 같아야 한다.
- 2-hop 조회 예시:

```cypher
MATCH (c:Company {canonical_id: $cid})-[r1]-(x)-[r2]-(y)
WHERE NOT x:Heartbeat AND NOT y:Heartbeat
  AND y <> c                                  -- c와 x 사이 관계가 2개 이상일 때 c로 되돌아오는 것 차단
  AND r1.source_date <= date($as_of) AND r2.source_date <= date($as_of)
RETURN c, r1, x, r2, y LIMIT 20
```

- Aura Free 정지 방지: 24시간마다 쓰기 쿼리를 실행한다(읽기 쿼리는 활동으로 안 쳐줌).

```cypher
MERGE (h:Heartbeat {id: 1}) SET h.ts = datetime()
```

---

## 6. LLM과 Agent

### 6.1 LLM 인터페이스
```python
class LLMClient(Protocol):
    def generate(self, system: str, user: str, json_schema: dict | None,
                 temperature: float = 0.0, max_tokens: int = 1500) -> LLMResult: ...
# LLMResult: text, parsed_json, model_id, latency_ms, input_tokens, output_tokens
```
- `bedrock.py`: boto3 `bedrock-runtime` Converse API. 모델 ID는 `app.yaml`에서 읽는다(콘솔에서 확인한 값). 막히면 Nova ID로 전환.
- `ollama.py`: `/api/chat`. 구조화 출력은 `format`에 JSON 스키마를 넣고, 응답은 Pydantic으로 검증한다. 파싱 실패 시 1회 재시도.
- `factory.py`: `app.yaml`의 `llm.provider` 값 하나로 교체한다.
- OpenAI·GPT 어댑터는 만들지 않는다.

### 6.2 LangGraph 노드 (FinGraph 파이프라인)
1. `load_profile`: 애널리스트 YAML 로드
2. `fetch_financials`: `repo.get_quarterly(corp_code, as_of)`로 당기·직전분기·전년동기 조회 (4.5 순서: `available_at <= as_of` → 분기당 F 우선 1건 → QoQ/YoY)
3. `retrieve_kg`: 2-hop 관계 조회 (`source_date <= as_of`)
4. `retrieve_chunks`: pgvector top-k, 관계에 등장한 기업 포함 (`doc_date <= as_of`)
5. `draft`: LLM이 Signal·Key·Step과 맥락 문장만 생성한다. 실적표 숫자는 쓰지 않는다.
6. `verify`: 7장 규칙 적용
7. 실패 시 오류 목록을 프롬프트에 붙여 `draft`로 복귀. 최대 2회까지 재생성하고, 넘으면 경고를 붙여 종료한다.
8. `render`: 코드가 SQL 값으로 실적표를 그리고 마크다운을 조립한다.
9. `save`: `drafts`에 저장

### 6.3 LLM 출력 스키마 (Pydantic)
```python
class SourcedLine(BaseModel):
    text: str
    source_ids: list[str]          # rcept_no 또는 메모 doc_id

class DraftOutput(BaseModel):
    signal: str   # 확정·잠정 실적에서 포착한 핵심 수치 팩트 (SQL 값만 사용)
    key: str      # 컨콜·탐방 메모에서 확인된 실적 배경·동인 (근거 필수)
    key_source_ids: list[str]      # key의 근거 청크 doc_id (1개 이상)
    step: str     # KG로 연결된 밸류체인 영향 기업과 점검 포인트 (투자 판단 금지)
    context: list[SourcedLine]
```

---

## 7. Verifier 규칙

1. **수치 대조**: signal, key, step, context에서 재무 숫자만 추출해 허용 값 집합과 비교한다.
   - 실적표는 코드가 SQL 값으로 그리므로 대조 대상이 아니다. 대조 대상은 LLM이 쓴 문장뿐이다.
   - 추출 대상은 금액 단위(조원, 조, 십억원, 억원, 백만원)나 비율 단위(%, %p)가 붙은 숫자뿐이다.
   - 오탐 방지: 단위 없는 숫자, 분기·연도 표기(3Q26, 2026년, 3분기), 제품·공정명(HBM4, HBM3E, 1c, 321단, DDR5), 순서 표현(3줄, 2회)은 추출하지 않는다. 패턴은 `verify/whitelist.py`에 둔다.
   - 허용 오차는 문장에 쓰인 정밀도로 정한다. "83.3조원"은 ±0.05조원, "83조원"은 ±0.5조원, "83,334십억원"은 ±0.5십억원, "79.7%"는 ±0.05%p다. 그래서 83조원과 83,334십억원은 둘 다 통과한다.
   - 허용 값 집합 = SQL 원천값(원 단위, `get_quarterly` 결과에서 파생한 OPM·증감률 포함) ∪ 해당 실행에서 검색·주입된 청크 원문에 등장하는 숫자. 비교 전에 문장 숫자를 원 단위로 환산한다.
   - 이 집합에 없는 숫자는 불일치로 처리한다. key·context의 컨콜 숫자도 주입된 청크 원문에 있으면 통과한다.
   - `key_source_ids`와 context의 `source_ids`는 해당 실행에서 주입된 청크의 doc_id여야 한다(규칙 4).
2. **전환 규칙**: 기준값이 0 이하인 지표에 % 증감률을 쓰면 오류로 처리한다. 흑전·적전·적지를 써야 한다.
3. **Step 금지어**: `analysts/*.yaml`의 `banned_terms`(예: 매수, 매도, 목표주가, 저평가, 상향 여지, 투자의견)가 나오면 오류로 처리한다.
4. **출처 존재**: `key_source_ids`와 context의 모든 줄의 `source_ids`가 1개 이상 있고, 그 ID가 DB에 실제로 있어야 한다.
5. **리포트**: `{detected, corrected, attempts, final_status, errors[]}`
   - `detected`는 모든 시도에서 나온 불일치 건수다.
   - `corrected`는 재생성으로 해소된 건수다.
   - 평가표의 "Verifier 탐지/보정" 칸에 그대로 쓴다.

---

## 8. 출력 양식 (코드에 고정)

```markdown
# {종목명} ({종목코드}) {당기라벨} 실적 코멘트 초안
> {analyst yaml의 disclaimer}

### 핵심 요약
- **Signal:** {signal}
- **Key:** {key}
- **Step:** {step}

### 분기 연결 실적 추이 (단위: 십억원)
| 구분 | {전년동기} | {직전분기} | {당기라벨} | QoQ | YoY |
| :--- | ---: | ---: | ---: | ---: | ---: |
| 매출액 | | | | % 또는 흑전/적전/적지 | |
| 영업이익 | | | | | |
| 영업이익률 (%) | | | | %p | %p |
| 지배순이익 | | | | | |
자료: 전자공시(접수번호 {rcept_no})

### 밸류체인 영향 및 주요 맥락
- {context 각 줄}
자료: {문서명, 날짜. 가상 메모는 "(가상)" 표시}
```

- 열 순서는 시간 순서다(전년동기 → 직전분기 → 당기).
- 당기 라벨은 잠정이면 `3Q26P`, 확정이면 `3Q26`으로 쓴다.
- DRAM·NAND 등 부문별 행은 넣지 않는다(공시에 정형화된 값이 없음). 부문 이야기는 컨콜 인용으로 context에만 쓴다.
- 추정치(E 열), 목표주가, 투자의견, 회사 로고와 이름은 넣지 않는다. (예외: 10장의 애널리스트 CSV 추정치 비교를 켰을 때만 `추정치 대비(%)` 열과 비교 문장을 붙인다)

애널리스트 설정은 2개로 나눈다. 5개 종목을 둘 중 하나에만 넣고, 초점 KPI와 문체로 차별화한다.

`configs/analysts/memory.yaml` 예시:
```yaml
analyst_id: memory
coverage: []            # 삼성전자·SK하이닉스 stock_code (Phase 0 결과로 확정)
template_style: signal_key_step
focus_kpis: [영업이익률, HBM, DRAM·NAND 업황]     # Key·Step 문장에서 우선 다룰 주제
tone: "수급·가격 사이클 중심, 짧은 단문"
disclaimer: "증권사 리서치 구조 참고 · AI 초안 (추정치·투자의견 미포함)"
banned_terms: [매수, 매도, 목표주가, 저평가, 고평가, 상향 여지, 투자의견]
retrieval: {chunks_top_k: 6, kg_limit: 20}
```

`configs/analysts/equipment.yaml` 예시:
```yaml
analyst_id: equipment
coverage: []            # 소부장 3종 stock_code (Phase 0 결과로 확정)
template_style: signal_key_step
focus_kpis: [수주·고객사 CAPEX, 영업이익률]
tone: "고객사 투자 계획과 납품 일정 중심"
disclaimer: "증권사 리서치 구조 참고 · AI 초안 (추정치·투자의견 미포함)"
banned_terms: [매수, 매도, 목표주가, 저평가, 고평가, 상향 여지, 투자의견]
retrieval: {chunks_top_k: 6, kg_limit: 20}
```

---

## 9. 평가 (2×2)

### 9.1 정답셋 `data/gold/eval_set.jsonl` (N=20, 측정 전에 고정)
```json
{"id": "Q01", "stock_code": "000660", "fy": 2026, "q": 3, "as_of": "YYYY-MM-DD",
 "expected": {"revenue_bn": 0, "op_bn": 0, "opm_pct": 0.0, "net_ctl_bn": null,
              "qoq": {"revenue": "", "op": ""}, "yoy": {"revenue": "", "op": ""}},
 "expected_2hop": [["SK하이닉스", "SUPPLIES_TO", "X", "AFFECTS", "Y"]],
 "expected_sources": ["rcept_no 또는 메모 doc_id"]}
```
- 정답 수치는 SQL로 뽑은 뒤 DART 원문과 손으로 대조해 확정한다. 파이프라인 결과를 정답으로 쓰지 않는다.
- 2-hop 정답은 KG를 돌리기 전에 메모를 보고 손으로 적는다.

### 9.2 실행 조합
| 파이프라인 | 정의 |
| --- | --- |
| Baseline | 같은 pgvector 청크(`doc_date <= as_of`)와 같은 8장 출력 양식을 쓴다. 프롬프트는 별도 파일 `baseline_v1.md`를 쓰며, SQL 값 주입·KG·Verifier 없이 LLM이 청크만 보고 실적표와 요약을 직접 작성한다. (6.2의 `draft_v1.md`는 실적표 숫자를 쓰지 않으므로 Baseline에 쓰지 않는다) |
| FinGraph | 6.2 전체 |

모델은 Bedrock과 Qwen2.5 7B 두 가지다. 2×2 = 4개 조합 × 20문항이며, 모두 temperature 0으로 1회 실행한다. 원본 출력은 `eval/results/{pipeline}_{model}.jsonl`에 저장한다.

### 9.3 지표 (결과는 건수로 표기, 예: 18/20)
- **수치 정확도**: 문항의 모든 수치(실적표 + 요약 문장)가 정답과 일치하면 1
- **2-hop 반영**: 정답 2-hop 관계 중 하나 이상을 정확히 언급하면 1
- **출처 일치**: 인용한 공시 접수번호나 탐방·NDR 문서명·날짜가 원천과 맞고, 해당 문장을 뒷받침하면 1. 사람이 판정하며, `eval/` 에 CSV 태깅 도구를 둔다.
- **Verifier 탐지/보정**: FinGraph 조합만 해당. Baseline은 "해당 없음"
- 응답시간은 기록만 하고 비교표에는 넣지 않는다(하드웨어가 달라서).

`eval/report_table.py`는 PDF에 붙일 마크다운 표를 출력한다.
```
| 조합 (N=20) | 수치 정확도 | 2-hop 반영 | 출처 일치 | Verifier 탐지/보정 |
```

---

## 10. 하지 말 것

- 데이터·수치·API 필드명을 추측해서 쓰지 않는다.
- OpenAI·GPT 어댑터를 만들지 않는다. 돌려보지 않은 구성은 코드와 문서에 넣지 않는다.
- "SK증권" 같은 특정 회사명을 코드, 저장소 이름, 기본 문구에 하드코딩하지 않는다. 회사별 문구는 YAML로만 넣는다.
- 가상 메모를 실제 자료처럼 쓰지 않는다. 파일명은 `SYN_`으로 시작하고, `is_synthetic=true`로 두고, UI에 "가상" 배지를 붙인다.
- 이전 직장의 기밀, 고객 정보, 비공개 데이터를 쓰지 않는다.
- `.env`, 키, 토큰을 커밋하지 않는다.
- 추정치·목표주가·투자의견을 생성하지 않는다.
  - 예외(2026-12-21 사용자 승인, `docs/contract_requests.md`): **애널리스트가 입력한 CSV 추정치와 실적을 비교하는 기능만** 허용한다. 모델이 추정치를 만들지는 않는다.
  - 기본은 꺼짐(`FINGRAPH_ESTIMATES_ENABLED=true`일 때만 켬). 평가(`eval/run_eval.py`)는 설정과 관계없이 끈다. 추정치는 LLM 프롬프트에 넣지 않는다.
  - 작성일(`written_at`)이 `as_of` 이하인 행 중 최신 1행만 쓴다(4.6). 연결 기준 실적만 비교하고, 계산은 원 단위, 추정치나 실적이 0 이하이면 흑전·적전·적지 규칙을 따른다.
  - 비교율과 "상회·하회" 문장은 코드가 계산해 쓴다. 켰을 때 실적표에 `추정치 대비(%)` 열이 붙고 면책 문구의 "추정치·투자의견 미포함"은 "(가상) 추정치 포함 · 투자의견 미포함"으로 바뀐다.
  - 가상 추정치는 파일명 `SYN_`, `is_synthetic=true`, 화면·초안에 "가상 추정치" 표시를 단다(`data/estimates/README.md`).
- `as_of` 이후 문서·재무·관계를 검색하거나 인용하지 않는다(4.6).
- 1장 '향후 확장'에 적힌 기능(차트 이미지, PDF 레이아웃, 공시 모니터링·Webhook, 타 섹터, 유료 컨센서스)은 마감 전에 추가하지 않는다.

---

## 11. API와 UI

### FastAPI
| 메서드 | 경로 | 내용 |
| --- | --- | --- |
| POST | `/drafts` | `{analyst_id, stock_code, fy, q, as_of?, mode: cached|live}`. `stock_code`는 해당 `analyst_id`의 coverage에 있어야 한다. `as_of`를 생략하면 4.6 기본값. live는 `X-Access-Code` 헤더와 일일 상한 확인 |
| GET | `/drafts/{id}` | 초안 마크다운 + JSON + Verifier 리포트 |
| POST | `/feedback` | `{draft_id, is_approved, error_type, analyst_edit}` → `feedback_logs`. `model_id`·`prompt_version`은 클라이언트에서 받지 않고, 서버가 `drafts`에서 `draft_id`로 조회해 기록한다 |
| GET | `/health` | DB·Neo4j·Ollama 연결 상태 |

### Streamlit
- 애널리스트 설정 → 종목 → 분기를 선택하면 미리 생성한 결과를 즉시 보여준다(기본 모드, 비용 0).
- "실시간 생성" 버튼은 접근 코드를 입력해야 열리고, 하루 호출 상한(`app.yaml`의 `demo.daily_cap`)을 지킨다.
- 검수 영역: 승인, 수정(텍스트 편집), 오류 유형 태깅 → `feedback_logs` 저장
- KG 탭: 해당 종목의 2-hop 관계와 근거 문장 표
- 평가 탭: 2×2 결과표

---

## 12. 배포

- `docker-compose.yml`: `api`, `ui`, `postgres`(pgvector), `ollama`(bge-m3만 pull). Neo4j는 Aura(외부).
- EC2 t3.medium + 스왑 4GB. 보안그룹은 필요한 포트만 연다.
- S3: `raw/`(공시 원문), `drafts/`(생성 초안) 적재
- 크론(EC2 또는 GitHub Actions): 24시간마다 Aura Heartbeat 쓰기
- AWS Budgets 알림: EC2 예상 요금에 여유분을 더해 설정한다. 알림은 과금을 막지 않으므로, 실제 차단은 코드의 일일 상한이 한다.
- `scripts/build_cache.py`: 데모 기본 화면용 결과를 미리 생성해 DB와 S3에 저장

---

## 13. 진행 단계와 컷 라인

| Phase | 시점 | 할 일 | 완료 기준 |
| --- | --- | --- | --- |
| 0 사전 점검 | 12-20(일) 밤 | `preflight_bedrock.py`(Anthropic 첫 사용 양식, 막히면 Nova), `check_prelim.py`(후보 종목별 최근 4분기 잠정실적 공시 유무 표), `time_local_llm.py`(Qwen 1건 추론 시간) | Bedrock 응답 1회 성공, 5개 종목 확정, 평가 소요 시간 추정 |
| 1 골격 | 12-20(일) 밤 | 디렉토리, docker-compose(postgres+ollama), `schema.sql`, config 로더 | `docker compose up` 후 `/health` 정상 |
| 2 데이터 | 12-21(월) | OpenDART 수집, 4Q 차감, 잠정 파서 1~2양식, `get_quarterly`, 단위·전환 규칙 테스트 | 20문항 실적 수치가 DART 원문과 일치(테스트 통과) |
| 3 지식 | 12-21(월) | 메모 3~5건 작성(가상 표시), 트리플 추출·확인·MERGE 적재, 청크·임베딩 | 2-hop 조회 결과 확인, pgvector 검색 동작 |
| 4 Agent | 12-22(화) 오전 | LLM 어댑터 2종, LangGraph, Verifier, 렌더러 | 한 종목 초안이 8장 양식으로 생성되고 Verifier 리포트가 저장됨 |
| 5 평가 | 12-22(화) 오후~밤 | 정답셋 확정, Baseline, 2×2 실행(Qwen은 야간 배치), 결과표 | `report_table.py` 출력 |
| 6 서비스 | 12-22(화) 밤 | FastAPI, Streamlit, 캐시 생성, **로컬 화면으로 1분 시연 영상·10초 GIF 녹화**, README 첫 화면 | 로컬에서 시연 흐름 끝까지 동작, 영상(YouTube 일부공개) 링크와 `docs/assets/demo.gif` 확보 |
| 7 배포 | 12-23(수) 오전 | EC2, S3, 크론, Budgets | 공개 URL 동작 (영상은 6에서 이미 확보했으므로 배포가 막혀도 제출물은 완성) |

컷 라인(화요일 정오에 늦어진 경우):
0. 시연 영상과 README 첫 화면은 EC2 배포보다 먼저 끝낸다. 서류 심사자는 라이브 URL보다 영상과 README를 먼저 본다.
1. 실시간 생성을 빼고 캐시 모드만 배포한다.
2. KG 관계 수를 줄인다(메모 3건).
3. Verifier, 2×2 평가, 피드백 로그는 빼지 않는다. 포트폴리오의 핵심 증거다.

---

## 14. 커밋과 테스트 원칙

- Phase마다 `pytest`를 통과한 뒤 커밋한다. 커밋 메시지는 Phase 번호로 시작한다.
- 꼭 둘 테스트:
  - 4Q 차감 계산
  - 단위 변환과 반올림
  - 흑전·적전·적지 판정
  - Verifier 수치 추출과 대조
  - Step 금지어 탐지
  - Verifier 오탐 방지: HBM4, 3Q26, 2026년, 1c, 3줄은 추출되지 않고, 83조원과 83,334십억원은 같은 값으로 통과하는지
  - as_of 필터: as_of 이후 날짜의 청크·관계·재무가 결과에 나오지 않는지
  - 별칭 정규화: SK하이닉스, SK 하이닉스, 하이닉스가 같은 canonical_id로 바뀌는지
  - MERGE 재적재 시 노드·관계 수가 그대로인지
  - 연결·별도 혼용 금지: 4Q 차감에 OFS 값이 섞이면 오류가 나는지
- 구현 중 실제로 부딪혀 고친 문제(예: Verifier 오탐, 적자 기저 증감률, 잠정실적 단위 혼용)는 `docs/troubleshooting.md`에 문제·원인·해결·결과로 기록한다. 포트폴리오 6번 '해결한 문제 1건'에 쓴다.
- 아래 3가지는 1차 실무 면접 '상세 포트폴리오'의 원본이므로 반드시 커밋한다(gitignore 금지).
  - `docs/troubleshooting.md`: 문제가 생겨 고친 직후 그 커밋에서 함께 기록한다. 몰아서 쓰지 않는다.
  - `eval/results/{pipeline}_{model}.jsonl`: 2×2 원본 출력 4개와 `report_table.py` 출력 표.
  - Verifier 오탐 방지 테스트(`tests/`)와 그 실행 결과. 오탐 사례를 고쳤다면 고치기 전 실패 케이스를 테스트로 남긴다.
- 커밋 이력은 squash·날짜 수정 없이 그대로 둔다. Phase별 커밋이 작업 과정의 증거다.

### README 첫 화면 (스크롤 없이 보이는 범위)

서류 심사자가 링크를 열지 않아도 60초 안에 판단할 수 있게 아래 순서로 둔다.

1. 한 줄 소개 + `▶ 1분 시연 영상` 링크(YouTube 일부공개) + 데모 URL
2. `docs/assets/demo.gif` (10초 이내): 초안 생성 → Verifier 리포트 → 피드백 저장. 실제 실행 화면을 쓰고 연출하지 않는다.
3. `docs/assets/architecture.png`: 수집 → SQL/KG/pgvector → LangGraph(draft·verify) → 렌더·검수
4. 2×2 실측표(9.3 형식, 건수 표기)

그 아래에 실행 방법, 설계 원칙("AI는 추정치·투자의견을 쓰지 않고, 확정 수치 정리와 근거 대조만 맡는다"), 한계(본인 태깅 평가셋, 가상 메모, 컨센서스 미반영, Verifier는 문장 속 지표명·증감 방향 오류를 잡지 못함, 정정공시 이력 미보존)를 적는다.
