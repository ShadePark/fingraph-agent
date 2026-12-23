# 트러블슈팅 기록

실제로 막혔다가 해결한 문제만 적는다. 형식: 문제·원인·해결·결과 (CLAUDE.md).

### 2026-12-21 삼성전자 잠정실적이 분기마다 2건 (Phase 2)
- 문제: 삼성전자 `list.json`에서 분기마다 "(잠정)실적" 공시가 2건 이상 나왔다. 3Q26: 20261008800004(10-08), 20261029800087(10-29), 20261029800099(10-29, 10-08건의 [기재정정]). `financials` PK(corp_code, fiscal_year, quarter, status)에는 P 행이 1개만 들어간다.
- 원인: 월초 공시는 조원 단위 소수 2자리, 매출·영업이익만 있고 순이익 칸이 "-"다. 월말 공시는 억원 단위이고 지배순이익까지 있다. 월초 값은 월말에 기재정정된다(매출 195.00 → 195.25조원).
- 해결: 분기별로 [기재정정]이 아닌 잠정 공시 중 접수일이 가장 늦은 것(월말)을 `status='P'`로 쓰고 `as_of` 기본값도 그 접수일로 둔다. 월초 공시는 공시 청크로만 적재한다. 지배순이익이 있고 단위가 더 촘촘해서다(사용자 결정, 이 기록과 같은 커밋).
- 결과: 삼성전자 4Q25~3Q26 4개 분기 모두 월말 건이 선택됨. 매출·영업이익 8/8이 확정 재무와 억원 반올림 범위 안에서 일치, 지배순이익 3/4 일치(4Q25는 잠정 19,292,000백만원, 확정 19,292,054백만원으로 확정 단계에서 값이 바뀜).

### 2026-12-21 잠정실적과 분기보고서가 같은 날 접수돼 as_of 기본값에서 확정값이 나옴 (Phase 2)
- 문제: 20문항 점검(scripts/check_quarterly.py)이 042700 1Q26에서 `PrelimParseError: 당기실적 기간 행을 하나로 특정할 수 없음: set()`로 멈춤. as_of=2026-05-15의 당기 행이 잠정(20260515801516)이 아니라 분기보고서(20260515001572)였다.
- 원인: 두 공시가 같은 날 접수돼 available_at이 같고, SPEC 4.5의 "둘 다 있으면 F 우선" 규칙대로 F가 선택됐다. 점검 스크립트가 당기 행을 항상 P로 가정하고 잠정 원문을 파싱했다.
- 해결: get_quarterly는 규칙대로 두고, 점검 스크립트가 F 행을 "F 우선(같은 날 확정 공시)"으로 표시하도록 고침. 같은 날 접수 회귀 테스트 추가 (16e61de). 평가에서 이 문항은 매출·영업이익만 쓰고, 확정값에는 있는 지배순이익은 한미반도체 순이익 제외 기준(README 평가 범위)에 맞춰 뺀다 (사용자 결정 2026-12-21).
- 결과: 20문항 중 19건 잠정 원문과 원 단위 일치, 1건 F 우선(원문 비교 안 함, 93390b9에서 집계 분리), 직전·전년동기 비교 분기 20/20 존재. integration 테스트 8 passed.

### 2026-12-21 Verifier가 단위 표기·부호가 다른 잘못된 숫자를 검사 없이 통과시킴 (Phase 4)
- 문제: 1d904e3 Verifier에서 "영업이익 8,300억 증가", "8,300억 원", "79.7％", "12.3퍼센트"는 추출되지 않아 검사 없이 통과했고, "5.2%포인트"는 %로 읽혀 다른 값 집합과 대조됐다. "영업이익 QoQ -37.6%"(실제 +37.6%)도 통과했고, "12.3%,4.1%"의 4.1%와 "50~83조원"의 50은 빠졌다.
- 원인: 단위를 SPEC 7 예시 5종(조원·조·십억원·억원·백만원)과 %·%p만 받았고, 전각 문자·띄어 쓴 "억 원"을 정규화하지 않았다. 허용 값 대조를 절댓값으로만 했고, 왼쪽 경계가 쉼표 뒤 숫자를 막았으며, 범위의 앞 숫자에는 단위가 없었다.
- 해결: NFKC 정규화와 "억 원" 붙여쓰기, 단위 확장(억·천억원·만원·원·퍼센트, %포인트·%pt·bp는 %p), 부호(-, −, △)를 명시한 SQL 비율·변화폭은 부호까지 대조, 쉼표 경계 수정, 범위 앞 숫자에 뒤 단위 적용 (이 기록과 같은 커밋).
- 결과: 위 입력을 고치기 전 실패 테스트 11건으로 남김. tests/test_verify.py 28 passed. 부호 없는 "57.9% 감소"는 계속 통과.

### 2026-12-21 검색 계약 변경 후 공시 청크 생성 실패 (Phase 3)
- 문제: 20261008800004 청크 단위 테스트가 RetrievedChunk 검증 중 chunk_id Field required로 실패했다.
- 원인: 3308b1e에서 검색 결과에 DB 발급 ID가 필수가 됐는데 적재 전에도 같은 모델을 생성했다.
- 해결: 적재 입력을 NewChunk로 분리하고 chunk_id 발급은 PostgreSQL에 맡겼다 (이 기록과 같은 커밋).
- 결과: 해당 공시를 포함해 단위 테스트 205건, 통합 테스트 18건 통과.

### 2026-12-21 공시 금액이 프롬프트에서 잘리고 재적재 때 근거 ID 변경 (Phase 3)
- 문제: 20261028800036과 20260128800709의 영업이익이 주입 텍스트에서 누락되거나 잘렸다. 테스트 DB에서 20261008800004를 다시 적재하자 청크 ID가 1·2에서 3·4로 바뀌었다.
- 원인: 적재 시 1,200자에 표 문맥을 추가했지만 파이프라인은 600자만 전달했다. 재적재는 기존 행을 삭제하고 새 ID를 발급했다.
- 해결: 단위와 제목을 포함해 600자 안에 표 행을 배치한다. 동일한 문서는 ID를 유지하며 임베딩을 갱신하고, 과거 초안이 참조하는 본문 변경은 차단한다 (이 기록과 같은 커밋).
- 결과: 두 공시 금액, 반복 적재 ID, 기존 초안의 근거 보존을 검증했다. 단위 220건과 격리된 fingraph_test 통합 21건 통과.

### 2026-12-21 Aura 접속이 ServiceUnavailable / SSLCertVerificationError로 실패 (Phase 3)
- 문제: neo4j+s:// 접속이 `ServiceUnavailable: Unable to retrieve routing information`, bolt+s:// 직접 접속은 `[SSLCertVerificationError] Connection Failed`. DNS 조회와 7687 포트 TCP 연결은 정상이었다.
- 원인: 이 개발 PC의 Windows 인증서 저장소에 Aura 서버 인증서 발급자(SSL Corporation)의 루트가 없어 TLS 검증이 실패했다. certifi CA 묶음으로는 같은 인증서가 검증됐다.
- 해결: `src/fingraph/db/graph.py` open_driver가 neo4j+s://를 neo4j:// + encrypted + TrustCustomCAs(certifi)로 바꿔 연결한다(검증은 끄지 않음). 해결 커밋 e48fb2d.
- 결과: Neo4j 5.27-aura 접속, 승인 트리플 6건 적재(노드 9·관계 6, 재적재 후 동일), 실제 2-hop 조회 경로 수가 고정 정답과 20/20 일치.

### 2026-12-21 평가 재개 시 마지막 결과와 다음 문항이 한 줄에 붙음 (Phase 5)
- 문제: 개행 없이 끝난 Q01 결과 뒤에 Q02를 기록하자 eval.metrics.load_results가 JSONDecodeError: Extra data로 실패했다.
- 원인: 기존 파일의 마지막 줄이 개행으로 끝난다고 가정하고 새 JSON을 바로 덧붙였다.
- 해결: 마지막 바이트가 개행이 아니면 구분용 개행을 먼저 추가하고 문항마다 저장을 완료한다 (이 기록과 같은 커밋).
- 결과: 임시 파일에서 Q01을 유지하고 나머지 19건만 모의 실행해 20건을 다시 읽었다. 네 조합에서 실패 문항만 재시도하는 동작도 확인했다.

### 2026-12-21 오프라인 단위 테스트에서 Windows TestClient 초기화 실패 (Phase 4)
- 문제: 추정치 비교 테스트와 함께 기존 API 테스트를 실행할 때 TestClient 초기화가 실패하고 종료 중 `ProactorEventLoop`의 `_ssock` 오류가 발생했다.
- 원인: 테스트 실행 시 `socket.socket.connect`를 일괄 차단해 Windows asyncio 내부 통신용 소켓까지 막았다.
- 해결: 실행 시 requests·botocore의 전송 함수와 psycopg 접속만 모의 처리했다. DB 연결 실패를 검사하는 기존 테스트에는 OperationalError를 반환했다 (이 기록과 같은 커밋).
- 결과: 단위 테스트 230건 통과. 통합 테스트 21건은 제외했다.

### 2026-12-21 Verifier가 흑전 지표와 같은 문장의 다른 지표 증감률을 전환 오류로 잡음 (Phase 5)
- 문제: 평가 스모크 Q06(fingraph_bedrock)에서 "매출액 165십억원(YoY +32.8%), 영업이익 11십억원(YoY 흑자전환)"의 +32.8%(매출 YoY, 실제 +32.77%)와 "영업이익률은 6.5%"가 transition 오류로 잡혀, 맞는 문장을 재생성 2회 후 warning으로 끝냈다(detected 8, corrected 4).
- 원인: 전환 규칙이 문장 안에 흑전 지표명(영업이익)과 방향어(YoY)가 있으면 그 문장의 모든 %를 그 지표의 증감률로 봤다.
- 해결: % 숫자를 문장에서 가장 가까운 앞쪽 지표명(매출·영업이익률/OPM·영업이익·순이익)에 붙여 판정하고, 영업이익률은 별도 지표로 본다. 고치기 전 실패 사례를 tests/test_verify.py에 남김 (이 기록과 같은 커밋).
- 결과: tests/test_verify.py 29 passed(기존 흑전 % 탐지 테스트 유지). 스모크 재실행 결과는 다음 커밋 메시지에 기록.

### 2026-12-21 공시 표의 단위 없는 숫자가 Verifier 허용 값에서 빠져 맞는 누계 실적을 오류로 판정 (Phase 5)
- 문제: 평가 스모크 Q20(fingraph_bedrock)에서 Key의 "누계 영업이익은 181,487십억원"(주입 청크 254: 누계실적 181,486,709)이 number 오류로 남아 재생성 2회 후 warning(detected 10, corrected 7).
- 원인: 공시 표는 숫자에 단위를 붙이지 않고 표 머리에 "단위 : 백만원"으로 한 번만 쓴다. 추출기는 단위가 붙은 숫자만 허용 값에 넣었다(SPEC 7은 주입 청크 원문의 숫자를 허용 값으로 정의).
- 해결: 청크에 단위 선언이 있으면 천 단위 쉼표가 있는 숫자를 그 단위로 환산해 허용 값에 넣는다(전화번호·연도 제외). 표 머리가 "단위 : 백만원, %"면 증감율 열의 소수(547.3 등)도 %로 허용한다(재실행에서 "+547.3%" 남음을 보고 추가). 같은 스모크의 Baseline Q20 "maxTokens 1500에서 잘림"은 Baseline 출력 상한을 3000으로 분리. 실패 사례 테스트 추가 (이 기록과 같은 커밋).
- 결과: tests/test_verify.py 31 passed(단위 선언이 없으면 계속 불허 테스트 포함). 스모크 재실행 결과는 다음 기록·커밋에 남김.

### 2026-12-22 feat/knowledge 머지 후 draft_v1 평가가 재현되지 않음 (Phase 4)
- 문제: 머지(be90c59) 리뷰에서 `Deps.prompt_version` 기본값이 draft_v2로 바뀌어 `eval/run_eval.py`가 v2로 실행되고, Step KG 조립(`render_step`)·관계 검증(`check_kg_relations`)이 draft_v1에도 적용됨을 확인. v1 회귀 테스트에서 관계 검증 때문에 ('pass', 1)이 아니라 ('warning', 3)으로 끝났다.
- 원인: 새 Step·관계 로직이 프롬프트 버전과 관계없이 verify_node·render에 들어갔고, run_eval이 프롬프트를 지정하지 않고 Deps 기본값에 기댔다.
- 해결: 두 로직을 draft_v2에만 적용, run_eval은 `--prompt`(기본 draft_v1)를 받고 v2 결과는 `{pipeline}_{model}_draft_v2.jsonl`로 분리. 서비스 기본값은 draft_v2 유지 (이 기록과 같은 커밋).
- 결과: 저장된 draft_v1 평가 40건(fingraph_bedrock·qwen)을 머지 후 코드로 다시 렌더링 40/40, 마지막 시도 Verifier 오류 40/40 일치. v1 회귀 테스트 1건·run_eval 테스트 2건 추가.

### 2026-12-22 평가 Baseline 초안이 쌓인 뒤 실제 파이프라인 /drafts가 500 (Phase 5)
- 문제: 로컬 API(실제 파이프라인 모드) `GET /drafts`가 `500 Internal Server Error`, 로그는 `ValidationError: 1 validation error for DraftOutput … input_value=None`.
- 원인: Baseline 평가 초안 51건(baseline_v1)은 구조화 출력이 없어 `drafts.output_json`이 NULL인데, 목록·단건·종목 분기 조회 SQL이 pipeline을 가리지 않아 이 행을 `DraftOutput`으로 바꾸다 실패했다. 종목 분기 조회는 최신 행을 고르므로 Baseline 행이 캐시 초안으로 잡힐 수도 있었다.
- 해결: `api/pipeline_service.py` 공통 SELECT에 `d.pipeline = 'fingraph'` 조건 추가, Baseline 행이 섞인 DB로 목록·단건·분기 조회를 검사하는 통합 테스트 추가 (이 커밋).
- 결과: 수정 전 새 통합 테스트 실패 → 수정 후 integration 23 passed, unit 347 passed. 로컬 `GET /drafts` 200, FinGraph 초안 75건(draft_v1 55, draft_v2 20) 반환.

### 2026-12-22 로컬 화면에서 종목·분기를 바꿀 때마다 약 7초 지연 (Phase 7)
- 문제: 시연 녹화 준비 중 Streamlit에서 애널리스트·분기를 바꿀 때마다 재실행에 7.2초가 걸렸다. API 응답 시간은 `GET /drafts` 2.09초, `GET /drafts/{id}/evidence` 2.07초였다.
- 원인: 로컬 `.env`에 `POSTGRES_HOST`가 없어 기본값 `localhost`를 썼다. Windows에서 `localhost`는 `::1`과 `127.0.0.1`로 풀리는데, Docker Postgres는 `127.0.0.1:5432`에만 열려 있다. 그래서 DB 연결마다 `::1` 시도가 2.04초 만에 실패한 뒤 IPv4로 넘어갔다(직접 연결 측정: `localhost` 2.085초, `::1` 실패 2.041초, `127.0.0.1` 0.02초).
- 해결: 로컬 `.env`에 `POSTGRES_HOST=127.0.0.1`을 추가했다(`.env`는 커밋하지 않음, 코드 변경 없음). 개발·배포 compose는 api 컨테이너에 `POSTGRES_HOST: postgres`를 직접 지정하고 `env_file`을 쓰지 않아 이 값이 컨테이너에 들어가지 않는다(`docker compose config`로 두 설정 모두 `POSTGRES_HOST: postgres` 확인).
- 결과: `GET /drafts` 2.09초 → 0.08초, `GET /drafts/{id}/evidence` 2.07초 → 0.04초.

### 2026-12-23 draft_v3 Q16 IR 인용이 세 번 모두 "연속된 quote" 오류 (Phase 5)
- 문제: draft_v3 평가 Q16(삼성전자 3Q26)이 세 번의 시도 모두 "지정한 청크 본문에서 연속된 quote" 오류로 Key를 잃고 "공시에서 원인 확인 불가"가 됐다.
- 원인: IR 청크 940(삼성전자 3Q26 IR발표자료 p.7)의 한 항목이 PDF 기호 글꼴 화살표 글머리표 U+F0D8(사용자 정의 영역, 화면에 안 보임)로 시작했다. 모델 quote에는 이 문자가 빠져 본문의 연속 구절이 되지 못했다. 적재기의 `_BULLET`은 `•·▪➢-`만 지웠다. `fingraph_v3` IR 청크 중 U+F0D8이 든 것은 3개였고, 같은 quote는 두 항목에 걸쳐 있기도 했다.
- 해결: `src/fingraph/ingest/ir_chunks.py`의 `_BULLET`에 U+F000~F0FF와 흔한 도형 글머리표를 넣고, 여러 항목을 잇는 IR 인용은 draft_v3_1에서 인용 오류로 막았다(docs/draft_v3_1_rules.md 3·4장, 이 커밋). `fingraph_v3`은 보존하고 `fingraph_v3_1`에 다시 적재한다.
- 결과: 단위 테스트(U+F0D8 제거, 항목 경계 인용 차단) 통과, unit 436 passed, integration 26 passed. 평가 결과는 미측정.

### 2026-12-23 draft_v3.2 전망 페이지 비율 규칙이 삼성전자 IR 원인 줄을 통째로 지움 (Phase 5)
- 문제: "서술 줄의 절반 이상이 전망 표현이면 쪽 전체를 전망" 규칙을 넣자 `test_ir_pdf_classification_separates_causes_from_outlook_and_skips_disclaimer`가 `assert len(summary.change_reasons) == 1` → `0 == 1`로 실패했다.
- 원인: 삼성전자 IR 쪽 구성(경영실적 원인 1줄 + "전망" 제목 + 전망 1줄)에서 제목 아래 전망 줄까지 세어 1/2 = 50%가 되었다. 그 결과 쪽 전체가 전망으로 바뀌었다. 제목 아래 줄은 원래 제목 때문에 전망으로 분류되므로 중복으로 센 것이다.
- 해결: 비율은 첫 전망 제목 앞의 서술 줄만 센다(`_is_outlook_page_v32`, docs/draft_v3_2_rules.md 3장 해석, f574913). 제목 판별은 `_is_outlook_heading` 하나로 합쳤다.
- 결과: unit 471 passed, integration 28 passed. 20문항 IR 자료 추출에서 삼성전자 원인 항목 56 → 56으로, 이 규칙이 지운 원인은 0개다.

### 2026-12-23 manifest에 holdout_2024 행을 더하자 manifest 테스트 2건 실패 (Phase 5)
- 문제: 20문항 결과 커밋 전 pytest가 `2 failed, 469 passed`였다. 실패 내용은 `assert len(rows) == 52` → `60 == 52`, `KeyError: ('005930', '3Q24')`였다. 출력 끝줄만 본 명령이 종료 코드를 가려 그대로 커밋됐다(973fdc8·8ea33a3 본문의 테스트 결과가 틀림).
- 원인: `tests/test_ir_materials.py`가 manifest 행 수와 holdout 집합(`eval_question_id == "holdout"`)을 고정하고 있었다. 새 태그 `holdout_2024` 행은 정답지 문항으로 취급돼 `load_eval_cutoffs`에서 찾지 못했다.
- 해결: 테스트에 holdout_2024 집합(두 회사 × 3Q24·4Q24 × 2종)과 `holdout*` 태그 처리를 반영했다(41efc6e). 추출·적재·평가 코드는 바꾸지 않았다.
- 결과: unit 471 passed.
