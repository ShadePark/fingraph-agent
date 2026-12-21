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
