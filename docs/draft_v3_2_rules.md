# draft_v3.2 규칙 (평가·holdout_2024 전 고정, 2026-12-23)

draft_v3.1 판정 시트(docs/draft_v3_1_results.md 「판정 결과」)에서 확인된 두 가지만 고친 프롬프트 `draft_v3_2`의 규칙이다.
- 확인된 문제: 사업부 설명이 부문 표기 없이 전사 원인으로 읽힘, 분기 원인 자리에 연간 실적 설명이나 전략·계획 문구가 들어감.
- 회사·문항 전용 규칙과 새 기능은 넣지 않는다.
- 이 문서와 고친 코드·테스트를 커밋한 뒤에만 2024년 IR 자료를 모으고 연다.
- 결과를 보고 규칙을 고쳐 다시 돌리지 않는다.

바꾸지 않은 것은 docs/draft_v3_rules.md와 docs/draft_v3_1_rules.md를 그대로 따른다.
- 검색 6자리 배정, Key 출처, DART 숫자만 인정, 표 행 맥락 제거, Step
- IR 항목 경계 인용 차단, 원인 분류 1~5번

서비스 기본값 `draft_v2`, `draft_v1`·`v2`·`v3`·`v3_1`의 동작과 저장된 결과·문서, DB `fingraph_v3`·`fingraph_v3_1`은 그대로 둔다.

## 1. 데이터 격리

- **DB:** 새 복사본 `fingraph_v3_2`를 만들고 v3.2 적재·평가는 여기서만 한다.
  - 운영 DB `fingraph`를 전체 복사한다.
  - `src/fingraph/db/migrations/001_ir_chunks.sql`, `002_ir_section.sql`을 차례로 적용한다.
- **보존:** 적재기는 `--db fingraph_v3`, `--db fingraph_v3_1`, 운영 DB를 거절한다. `fingraph_v3_2`와 `*_test`만 받는다.
- **적재기** `eval/experiments/ir_materials/load_v3.py`:
  - `--raw-root`를 여러 번 줄 수 있다. manifest의 `local_file`을 앞의 폴더부터 찾는다(기존 자료는 IR 작업 폴더, 2024 자료는 이 저장소의 `data/raw/ir_materials/`).
  - `--holdout-tag holdout_2024`를 줄 때만 그 태그의 행을 넣는다.
  - 문서 단위로 기존 청크(쪽·구분·본문·`ir_section`)와 비교해 바뀐 문서만 다시 넣는다. 그래서 holdout을 더해도 20문항 평가 때의 청크 ID가 바뀌지 않는다.
  - 적재 기록은 `v3_2_load.csv`(holdout은 `v3_2_load_holdout2024.csv`)다. v3·v3.1 기록은 보존한다.
- **평가 스크립트** `eval/run_eval.py`:
  - `draft_v3_2`는 `fingraph_v3_2`에서만 돈다. 다른 프롬프트는 `fingraph_v3_2`에서 돌지 않는다.
  - `--holdout-tag holdout_2024`는 `fingraph` 파이프라인 · `draft_v3_2`에서만 쓴다. 결과는 `..._draft_v3_2_holdout2024.jsonl`에 따로 저장한다.
- **holdout 태그:** manifest의 `usability`나 `eval_question_id`가 `holdout`으로 시작하면 holdout 행이다.
  - draft_v3.1의 `--include-holdout`은 `holdout` 태그만 뜻하고 `holdout_2024`를 넣지 않는다.
  - holdout 행은 태그를 지정하지 않으면 늘 뺀다.

## 2. 수정 1: 사업부·섹션 제목을 인용문 밖에 표시 (`ir_section`)

- **저장:** `chunks.ir_section TEXT`(nullable) 열을 둔다.
  - `schema.sql`과 마이그레이션 `002_ir_section.sql`에 추가한다.
  - `RetrievedChunk`, `IrItem`, `IrChunk`에 선택 필드 `ir_section: str | None = None`을 둔다.
- **값을 정하는 규칙** (`fingraph.ingest.ir_chunks.section_title`): 회사별 사업부 사전을 쓰지 않는다. IR발표자료 슬라이드 첫 줄(앞뒤 공백만 뺀 원문)을 쓰되, 아래에 해당하면 `None`이다.
  - 보도자료
  - 25자 초과
  - 숫자 포함
  - 일반 표지·요약 제목: 사업 부문별 실적·매출, 재무실적, 경영실적, 실적 요약, 요약 재무·손익, 목차, Contents, Disclaimer, 유의사항, Appendix, 별첨, 감사합니다
- 한 쪽의 원인·전망 항목은 모두 같은 슬라이드 첫 줄에서 나오므로 청크의 `ir_section`은 그 쪽의 값이다.
- **검색:** `IrSearch`는 `to_jsonb(chunks) ->> 'ir_section'`으로 읽는다. 열이 없는 DB(`fingraph`, `fingraph_v3`, `fingraph_v3_1`)에서도 같은 SQL이 돌고 값은 `None`이다.
- **검증과 표시:**
  - `quotes.py`의 검증(`text`는 `quote` 그대로, 청크 원문의 연속 구절)은 바꾸지 않는다.
  - 최종 Key 조립(`_key_text`)에서만 IR 문장 앞에 접두를 붙인다.
    - `ir_section`이 있으면 `회사 설명({ir_section})에 따르면 {text}`
    - 없으면 기존대로 `회사 설명에 따르면 {text}`
  - 저장되는 인용(`retrieval.quotes`)은 모델 원문 그대로다.
- **프롬프트** `draft_v3_2.md`는 `draft_v3_1.md`와 같다. 바꾼 곳은 한 곳뿐이다: 접두를 코드가 붙인다는 문장에 "(사업부·섹션 제목 포함)"을 더했다. 모델에게 `ir_section`을 따로 보여 주지 않는다.

## 3. 수정 2: IR 분류기 일반 보정 (`extractor.py`)

1. **전망 페이지 보강:** IR발표자료 한 쪽이 아래 중 하나면 그 쪽 전체를 전망(`in_outlook=True`)으로 분류한다. 원인으로 가는 줄이 없다.
   - 상단 6줄에 `계획 유지`, `성장 계획`, `전략` 중 하나가 있다.
   - 서술 줄의 절반 이상이 `_OUTLOOK_TEXT_RE`(전망·예상·계획·기대 등)에 걸린다.
     - 서술 줄: 12자 이상이고, 숫자·기호만으로 된 표 줄이 아니며, 한글이 있는 줄이다.
     - **해석:** 서술 줄은 첫 전망 제목(예: "전망", "'26년 전망") 앞의 줄만 센다. 제목 아래 줄은 지금도 제목 때문에 전망으로 분류된다. 이 줄까지 세면 "경영실적 1줄 + 전망 1줄"로 된 쪽(기존 테스트의 삼성전자 IR 구성)이 통째로 전망이 되어 원인이 사라진다.
2. **연간 실적 분리:** 분기 IR 원인 후보(발표자료 줄, 보도자료 문장)에서 아래처럼 연간 범위를 명시한 문장은 원인에서 뺀다.
   - 해당 표현: `연간 기준`, `연간 최대`, `연간 매출`, `연간 영업이익`, `상반기 … 하반기`
   - `is_cause_statement`의 첫 검사다.
3. 이번에 하지 않는 것: 자평 단어 추가, PDF 차트 좌표 수정, 비주력 사업부 순위 변경.

**20문항 자료 사전 확인 (holdout 아님, 적재 전 추출만):** 고정 전에 바뀐 추출기로 20문항용 IR 자료를 추출해 봤다.

| 회사 | 원인 항목 (v3.1 → v3.2) | 원인 청크 (v3.1 → v3.2) |
|---|---:|---:|
| 삼성전자 | 56 → 56 | 23 → 23 |
| SK하이닉스 | 20 → 19 | 9 → 9 |

- 전망 페이지 보강 규칙이 20문항 자료에서 지운 원인은 없다.
- 이 결과를 보고 규칙을 바꾸지 않았다.

## 4. holdout_2024 자료 수집 (규칙 고정 커밋 뒤)

- **대상:** 삼성전자·SK하이닉스의 3Q24·4Q24 IR발표자료와 실적 보도자료
- **출처:** 공식 사이트만 쓴다(`samsung.com`, `skhynix.com`, `news.skhynix.co.kr`).
  - `robots.txt`를 먼저 확인한다. 막힌 경로는 받지 않고 우회하지 않는다.
  - 공식 페이지가 링크한 파일(예: 공식 IR 페이지의 첨부 PDF)은 그 링크 그대로 받는다.
- **저장:** 원본은 `.gitignore` 대상 `data/raw/ir_materials/`에만 둔다.
- **manifest:** `manifest.csv` 기존 행은 건드리지 않고 끝에 행을 추가한다.
  - `eval_question_id=holdout_2024`, `usability=holdout_2024`로 둔다.
  - 공개일과 그 출처(`date_source`)를 적는다. 공개일을 확인하지 못하면 `미확인`으로 두어 적재에서 빠진다.
  - 받지 못한 자료는 `local_file`을 비우고 사유를 `collection_status`에 적는다.
- 원본 PDF·HTML·전문은 Git에 넣지 않는다.

## 5. 평가

- **20문항:**
  - FinGraph + Claude(Bedrock), 20문항, 1회, 추정치 비교 끔
  - DB `fingraph_v3_2`, 프롬프트 `draft_v3_2`
  - 결과는 `eval/results/fingraph_bedrock_draft_v3_2.jsonl`
- **holdout_2024 (20문항 결과 커밋 뒤, 규칙·코드 변경 없이):**
  - `load_v3 --db fingraph_v3_2 --holdout-tag holdout_2024`로 추가 적재한다.
  - `run_eval --prompt draft_v3_2 --holdout-tag holdout_2024`로 1회 실행한다.
  - 문항은 manifest의 holdout_2024 행의 (종목, 분기)마다 1개, 최대 4문항이다. ID는 H2401부터.
  - as_of는 기존과 같이 DB financials의 `default_as_of`다. 실적 행이 없으면 "누락"으로 출력하고 건너뛴다.
  - 결과는 `eval/results/fingraph_bedrock_draft_v3_2_holdout2024.jsonl`이다. 20문항과 합치지 않는다.
- **재실행:** Bedrock 호출 오류로 실패한 문항만 같은 조건으로 다시 돈다. 내용을 보고 다시 돌리지 않는다.
- **비교:** `eval/compare_prompts.py`로 집계한다. 지표는 draft_v3·v3.1과 같다.
  - 20문항: `--versions draft_v2,draft_v3,draft_v3_1,draft_v3_2 --group-by draft_v3_2`
  - holdout_2024: `--holdout-tag holdout_2024` (정답지가 없어 수치 정확도는 "미측정")
- **판정 시트:** v3.2에서 원인을 쓴 문항만 모아 빈 HTML 시트 `eval/tags/cause_review_v3_2.html`을 만든다.
  - 20문항과 holdout_2024를 절로 나눈다.
  - AI 의견은 넣지 않는다. Git에 넣지 않는다.
