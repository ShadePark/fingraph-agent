# FinGraph-Agent 작업 규칙 (Codex용, 담당: knowledge)

기준 문서는 `SPEC.md`다. 작업 전 끝까지 읽고 10장 "하지 말 것"을 지킨다. 담당 범위는 SPEC 5장(지식그래프)과 Phase 3(메모·트리플·청크·임베딩)이다.

## 수정 가능 경로
- `src/fingraph/kg/`, `src/fingraph/embed/`
- `src/fingraph/ingest/chunker.py`, `src/fingraph/ingest/memos.py`
- `configs/ontology.yaml`, `configs/entities.yaml`
- `data/memos/`
- 위 코드의 테스트: `tests/test_kg_*.py`, `tests/test_embed_*.py`, `tests/test_chunker*.py`, `tests/test_memos*.py`, `tests/fixtures/knowledge/`
- Phase 3 완료 후에만: `eval/run_eval.py` 추가 허용 (정답셋 `data/gold/`과 결과표 검증은 사용자와 Claude가 맡는다)
- `docs/troubleshooting.md`: 맨 아래에 추가만 한다 (형식은 CLAUDE.md "트러블슈팅 자동 기록")

이 목록 밖의 파일은 고치지 않는다. 필요하면 `docs/contract_requests.md`에 요청한다.

## 계약 파일 6개: 읽기 전용
`src/fingraph/db/repo.py`(get_quarterly), `src/fingraph/llm/llm_client.py`, `src/fingraph/schemas.py`, `tests/fixtures/mock_response.json`, `src/fingraph/db/schema.sql`, `src/fingraph/config.py`
- 읽고 가져다 쓰기만 한다. 바꿀 일이 생기면 `docs/contract_requests.md` 표에 한 줄(날짜/요청자/파일/내용/이유/상태=대기)을 추가하고, 반영될 때까지 그 계약에 맞춰 작업한다.
- `tests/conftest.py`, `pyproject.toml`(의존성 추가 포함), `SPEC.md`, `CLAUDE.md`, `AGENTS.md`, `GEMINI.md`도 직접 고치지 않고 같은 방식으로 요청한다.

## 테스트
- pytest는 `fingraph_test` DB만 쓴다. `tests/conftest.py`가 `POSTGRES_DB`를 `fingraph_test`로 바꾸고, 이름이 `_test`로 끝나지 않으면 바로 멈춘다.
- DB가 필요한 테스트는 `@pytest.mark.integration`을 붙이고 `db_conn` 픽스처만 쓴다. 테스트에서 `.env`의 DB에 직접 접속하지 않는다.
- 단위 테스트는 네트워크 없이 돈다. 실행: `pytest`(단위), `pytest -m integration`(DB·Ollama 필요).
- 기대값은 실제 공시·메모에서 확인한 값만 쓰고 출처(접수번호·doc_id)를 주석에 남긴다.

## 꼭 지킬 도메인 규칙 (SPEC 4.6, 5장, 10장)
- `as_of` 필터: chunks 검색은 SQL에 `doc_date <= as_of`, Neo4j 관계는 `source_date <= as_of`. 검색 후에 거르지 않는다. 근사 벡터 인덱스(IVFFlat·HNSW)를 만들지 않는다.
- KG 적재는 `MERGE`만, 키는 `canonical_id`. 별칭 사전에 없는 이름은 적재하지 않고 검토 목록으로 보낸다.
- 가상 메모는 파일명 `SYN_` 접두사, `is_synthetic=true`. 실제 자료처럼 쓰지 않는다.
- `chunker.py`는 공시 본문(잠정실적·분기·사업보고서)도 `source_type='dart'`, `doc_date`=접수일로 적재한다(SPEC 4.1). 한 분기에 잠정실적이 2건인 회사는 월초 공시를 청크로만 적재한다(docs/troubleshooting.md 2026-12-21).
- 회사명·증권사명을 코드·프롬프트·테스트에 넣지 않는다. 회사명은 `configs/*.yaml`에만 둔다.
- 비밀값(.env)을 읽기만 하고 출력·커밋하지 않는다. SQL·Cypher는 파라미터 바인딩만 쓴다.

## 커밋
- 메시지는 Phase 번호로 시작한다: `Phase 3 feat: ...`. 본문에 실행한 테스트 결과 한 줄과 CLAUDE.md 도메인 불변식 5가지 확인 결과("불변식 5/5 확인" 또는 걸린 항목)를 적는다.
- 머지는 Claude가 diff 리뷰 후 한다. 머지 후 전체 pytest가 통과해야 다음 단계로 간다.
