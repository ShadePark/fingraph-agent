# FinGraph-Agent

OpenDART 공개 공시·재무와 지식그래프(Neo4j)·벡터 검색(pgvector)을 묶어 반도체 종목의 실적 코멘트 초안을 만들고, 초안의 모든 수치를 원천 데이터와 대조하는 리서치 보조 에이전트입니다.

- **시연 영상:** ▶ 1분 시연 영상 *(녹화 후 YouTube 일부공개 링크 등록 예정 · 시나리오: [`docs/demo_script.md`](docs/demo_script.md))*
- **라이브 데모 URL:** *(EC2 배포 후 등록 예정 · 배포 가이드: [`docs/deploy.md`](docs/deploy.md))*

---

## 데모 영상 · 스크린샷 (등록 예정)

> 로컬 시연 녹화 완료 후 실제 실행 화면으로 교체합니다(연출 금지).

- **10초 요약 GIF (`docs/assets/demo.gif`):** *(초안 조회 → Verifier 결과 → 피드백 저장 · 촬영 예정)*
- **화면 스크린샷 자리:**
  - `docs/assets/screen_01_draft_table.png` — 저장된 초안 조회 (`Signal / Key / Step` · 실적표 · 공시 접수번호 출처) *(촬영 예정)*
  - `docs/assets/screen_02_verifier.png` — Verifier 결과 (통과 초록 배지 / 경고 노란 배지·사유 · 재생성 횟수) *(촬영 예정)*
  - `docs/assets/screen_03_evidence.png` — 근거 패널 (검색 청크 `가상` 배지 · KG 2-hop 밸류체인 경로) *(촬영 예정)*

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

## 2×2 평가 결과 (측정 예정)

동일 평가 문항(`N=20`, 반도체 5종목 × 최근 4개 분기)에 대해 `Baseline`(pgvector 단독)과 `FinGraph`(SQL + KG + pgvector + Verifier)를 2개 모델로 비교합니다.

| 조합 (N=20) | 수치 정확도 | 2-hop 반영 | 출처 일치 | Verifier 탐지/보정 |
| :--- | :---: | :---: | :---: | :---: |
| Baseline + Qwen2.5 7B | 측정 예정 | 측정 예정 | 측정 예정 | 해당 없음 |
| Baseline + Amazon Bedrock | 측정 예정 | 측정 예정 | 측정 예정 | 해당 없음 |
| FinGraph + Qwen2.5 7B | 측정 예정 | 측정 예정 | 측정 예정 | 측정 예정 |
| FinGraph + Amazon Bedrock | 측정 예정 | 측정 예정 | 측정 예정 | 측정 예정 |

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
- 정답셋 및 출처 일치 평가는 작성자 본인 태깅 기준입니다.
- 탐방 메모는 공개 정보 기반으로 직접 작성한 가상 메모(`SYN_`)를 포함하며, 화면에 `"가상"` 배지로 구분합니다.
- 유료 컨센서스(FnGuide·Bloomberg)와 추정치·목표주가·투자의견은 1차 프로토타입 범위에서 제외했습니다.
- Verifier는 수치 값·전환 표기·금지어·출처 ID 존재를 대조하지만, 문장 속 지표명 혼동이나 증감 방향 표현 오류까지는 완전히 잡지 못합니다.
- 정정공시 전체 이력 보존 및 실시간 공시 모니터링·Webhook은 향후 확장 범위입니다.
- 화면의 문장별 근거는 문서(출처 ID) 단위로만 연결됩니다. `draft_v2`는 문장마다 원문 인용 구절과 청크를 검증해 저장하지만, 근거 API 응답에 이 값이 없어 화면은 그 문서의 청크를 나열할 뿐 인용한 구절을 짚어 표시하지 못합니다.
