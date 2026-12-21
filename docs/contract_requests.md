# 계약 파일 변경 요청

계약 파일은 Claude만 고친다. 다른 에이전트(Codex, Antigravity)는 이 표에 한 줄을 추가해서 요청하고, 계약 파일을 직접 고치지 않는다.
Claude는 작업을 시작할 때마다 이 파일부터 읽고 `대기` 요청을 처리한 뒤 상태를 바꾼다.

계약 파일 6개:
- `src/fingraph/db/repo.py` (`get_quarterly` 시그니처)
- `src/fingraph/llm/llm_client.py`
- `src/fingraph/schemas.py`
- `tests/fixtures/mock_response.json`
- `src/fingraph/db/schema.sql`
- `src/fingraph/config.py`

상태 값: `대기` → `반영 (커밋 해시)` 또는 `거절 (이유)`

| 날짜 | 요청자 | 파일 | 내용 | 이유 | 상태 |
| --- | --- | --- | --- | --- | --- |
| 2026-12-21 | Antigravity | pyproject.toml | dependencies에 `streamlit` 추가 | Streamlit UI(`ui/app.py`) 실행 및 배포 의존성 반영 | 반영 (c4a8e32) |
| 2026-12-21 | Antigravity | configs/app.yaml, src/fingraph/config.py | `demo.daily_cap` 설정 항목 추가 및 `AppConfig` 반영 | SPEC 11장·GEMINI.md 규칙상 live 일일 상한을 코드에 하드코딩하지 않고 `configs/app.yaml`에서 읽기 위함 | 반영 (c4a8e32, daily_cap=20) |
| 2026-12-21 | Antigravity | .env.example, docker-compose.yml | `DEMO_ACCESS_CODE` 환경변수 키 추가 및 api 서비스 전달 | live 생성 인증(`X-Access-Code`) 설정 누락 방지 | 반영 (5dca92e, 값이 없으면 api 시작 시 경고) |
| 2026-12-21 | Codex (knowledge) | pyproject.toml | dependencies에 공식 Python 드라이버 `neo4j` 추가 | SPEC §5의 Neo4j MERGE 적재·2-hop 조회·Heartbeat 실행에 필요 | 반영 (9d946b3, neo4j 6.4.1) |
| 2026-12-21 | Codex (knowledge) | api/pipeline_service.py, scripts/smoke_draft.py, 관련 테스트 | 실제 검색기로 VectorSearch(conn, OllamaEmbedder(...)) 및 요청별 Neo4j 세션의 GraphSearch(session) 주입, 세션 종료·장애 처리 검증 | 사용자 요청. 날짜순 조회와 빈 KG를 대체하고 서비스와 스모크의 검색 경로 통일 | 대기 |
| 2026-12-21 | Codex (knowledge) | api/pipeline_service.py, tests/test_api_pipeline.py | 근거 조회 SQL에 doc_date <= draft_as_of와 문서 ID 일치 조건 추가. 저장 청크·양쪽 관계의 미래 날짜 거부 | python-reviewer HIGH. d564ff9 병합 전 시점 누수 및 임시 ID 오연결 차단 | 대기 |
| 2026-12-21 | Codex (knowledge) | src/fingraph/agent/nodes.py, api/pipeline_service.py, 관련 테스트 | 평가용 kg_paths 유지, 본문·출처·날짜·가상 표시를 포함한 주입 근거 별도 저장 및 복원. 구형 6튜플은 근거 표시 생략 | python-reviewer HIGH. d564ff9에서 가상 관계가 실제 출처로 표시되는 문제 수정 후 병합 | 대기 |
| 2026-12-21 | Codex (knowledge) | ui/app.py, 관련 테스트 | 동일 분기에서 다른 캐시 선택 시 실시간 결과 우선 상태 해제 | python-reviewer MEDIUM. 선택한 초안과 화면 불일치 방지 | 대기 |
| 2026-12-21 | Codex (knowledge) | SPEC.md §10 | 사용자 승인으로 애널리스트 CSV 추정치 대비 실적 비교에 한해 예외 적용. 병합 시 Claude Code가 SPEC에 반영 | 기본 꺼짐, 평가·프롬프트 유지, 작성일 ≤ as_of, 가상 추정치 명시. 계약 파일·DB 스키마 유지 | 대기 |
