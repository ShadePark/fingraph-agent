-- SPEC 4.5 초안 기준. 금액은 모두 원 단위 정수(BIGINT), 십억원 변환은 조회 결과에서 한 번만 한다.
-- 분기 실적은 정적 뷰 없이 repo.get_quarterly(corp_code, as_of) 파라미터 쿼리로 읽는다.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE companies (
  corp_code   CHAR(8) PRIMARY KEY,
  stock_code  CHAR(6) UNIQUE NOT NULL,
  name        TEXT NOT NULL,
  sector      TEXT
);

CREATE TABLE disclosures (
  rcept_no   CHAR(14) PRIMARY KEY,
  corp_code  CHAR(8) NOT NULL REFERENCES companies,
  report_nm  TEXT NOT NULL,
  rcept_dt   DATE NOT NULL,
  kind       TEXT NOT NULL CHECK (kind IN ('prelim', 'quarterly', 'annual'))
);

CREATE TABLE financials (
  corp_code      CHAR(8) REFERENCES companies,
  fiscal_year    INT,
  quarter        INT CHECK (quarter BETWEEN 1 AND 4),
  status         CHAR(1) CHECK (status IN ('P', 'F')),   -- P=잠정, F=확정
  basis          CHAR(3) NOT NULL DEFAULT 'CFS' CHECK (basis IN ('CFS', 'OFS')),
  available_at   DATE NOT NULL,    -- 공시 접수일. as_of 필터에 사용
  revenue        BIGINT,           -- 3개월 값. NULL → "미기재"
  op_income      BIGINT,
  net_income_ctl BIGINT,           -- 지배주주 순이익
  rcept_no       CHAR(14) NOT NULL REFERENCES disclosures,  -- 4분기 F는 사업보고서 접수번호
  -- 분기당 P는 1건: 한 분기에 잠정실적이 2건이면 월말 공시만 P로 넣고 월초 공시는 chunks에만 넣는다
  -- (docs/troubleshooting.md 2026-12-21). CFS/OFS 혼용은 repo·4분기 차감 코드에서 막는다.
  PRIMARY KEY (corp_code, fiscal_year, quarter, status)
);

-- 근사 인덱스(IVFFlat·HNSW)는 만들지 않는다. doc_date <= as_of 필터와 겹치면 결과가 누락될 수 있다.
CREATE TABLE chunks (
  chunk_id     BIGSERIAL PRIMARY KEY,
  doc_id       TEXT NOT NULL,          -- rcept_no 또는 메모 파일명
  source_type  TEXT NOT NULL CHECK (source_type IN ('dart', 'concall', 'memo', 'ir')),
  doc_name     TEXT,
  doc_date     DATE NOT NULL,          -- as_of 필터에 사용. 날짜 없는 문서는 적재하지 않는다(IR은 공개일)
  corp_code    CHAR(8) REFERENCES companies,
  text         TEXT NOT NULL,
  is_synthetic BOOLEAN NOT NULL DEFAULT FALSE,
  embedding    VECTOR(1024),
  -- 선택 열(draft_v3, 2026-12-23): IR 청크 메타. IR이 아닌 청크는 모두 NULL
  ir_quarter   TEXT,                   -- 예: 2Q26
  ir_page      INT,
  ir_label     TEXT CHECK (ir_label IN ('원인', '전망')),
  ir_doc_type  TEXT,                   -- IR발표자료 | 보도자료
  ir_section   TEXT,                   -- 선택(draft_v3.2): IR발표자료 슬라이드 사업부·섹션 제목. 없으면 NULL
  CONSTRAINT chunks_ir_meta_check CHECK (
    (source_type = 'ir') = (ir_quarter IS NOT NULL AND ir_page IS NOT NULL AND ir_label IS NOT NULL)
  )
);

CREATE TABLE drafts (
  draft_id       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  analyst_id     TEXT NOT NULL,        -- configs/analysts/*.yaml의 analyst_id
  corp_code      CHAR(8) NOT NULL REFERENCES companies,
  fiscal_year    INT NOT NULL,
  quarter        INT NOT NULL CHECK (quarter BETWEEN 1 AND 4),
  pipeline       TEXT NOT NULL CHECK (pipeline IN ('baseline', 'fingraph')),
  model_id       TEXT NOT NULL,
  prompt_version TEXT NOT NULL,        -- 예: draft_v1
  as_of          DATE NOT NULL,
  output_json    JSONB,
  output_md      TEXT,
  attempts       INT,
  verifier_report JSONB,
  retrieval      JSONB,                -- 주입한 청크(chunk_id·doc_id·doc_date 등)·KG 경로·검색 질의. 평가(SPEC 9.3) 판정용
  latency_ms     INT,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE feedback_logs (
  id             BIGSERIAL PRIMARY KEY,
  draft_id       UUID NOT NULL REFERENCES drafts,
  model_id       TEXT NOT NULL,        -- 서버가 drafts에서 조회해 기록
  prompt_version TEXT NOT NULL,
  is_approved    BOOLEAN,
  error_type     TEXT CHECK (error_type IN ('수치오류', '출처누락', '인과비약', '기타')),
  analyst_edit   TEXT,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE call_quota (
  day   DATE PRIMARY KEY,
  count INT NOT NULL DEFAULT 0 CHECK (count >= 0)
);
