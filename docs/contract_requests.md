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
| 2026-12-21 | Antigravity | src/fingraph/schemas.py, src/fingraph/db/schema.sql | `DraftResponse`와 `drafts` 테이블에 근거(`chunks: list[RetrievedChunk]`, `kg_paths: list[KGPath]`) 확장 검토 | 서버 재시작 후에도 근거 패널이 청크·KG 경로를 일관되게 표시할 수 있도록 영속화 필요 (반영 전까지는 `GET /drafts/{id}/evidence`로 제공) | 대기 |
| 2026-12-21 | Antigravity | Dockerfile | `COPY ui ./ui` 추가 | 운영 override(`deploy/docker-compose.prod.yml`)의 `ui` 컨테이너가 바인드 마운트 없이 독립 이미지로 실행되도록 하기 위함 | 대기 |
| 2026-12-21 | Antigravity | .env.example | `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`, `S3_BACKUP_BUCKET` 키 이름 추가 및 EC2 IAM 역할 사용 안내 | Phase 7 운영 배포 시 Neo4j Aura·S3 백업 환경변수 일관성 확보 | 대기 |
