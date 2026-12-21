# FinGraph-Agent 작업 규칙 (Antigravity용, 담당: ui·api)

기준 문서는 `SPEC.md`다. 작업 전 끝까지 읽고 10장 "하지 말 것"을 지킨다. 담당 범위는 SPEC 11장(FastAPI, Streamlit)이다.

## 수정 가능 경로
- `api/`, `ui/`
- 위 코드의 테스트: `tests/test_api_*.py`, `tests/test_ui_*.py`, `tests/test_health.py`, `tests/fixtures/ui/`
- `docs/troubleshooting.md`: 맨 아래에 추가만 한다 (형식은 CLAUDE.md "트러블슈팅 자동 기록")

이 목록 밖의 파일은 고치지 않는다. 필요하면 `docs/contract_requests.md`에 요청한다.

## 계약 파일 6개: 읽기 전용
`src/fingraph/db/repo.py`(get_quarterly), `src/fingraph/llm/llm_client.py`, `src/fingraph/schemas.py`, `tests/fixtures/mock_response.json`, `src/fingraph/db/schema.sql`, `src/fingraph/config.py`
- 읽고 가져다 쓰기만 한다. 바꿀 일이 생기면 `docs/contract_requests.md` 표에 한 줄(날짜/요청자/파일/내용/이유/상태=대기)을 추가하고, 반영될 때까지 그 계약에 맞춰 작업한다.
- `tests/conftest.py`, `pyproject.toml`(의존성 추가 포함), `docker-compose.yml`, `Dockerfile`, `SPEC.md`, `CLAUDE.md`, `AGENTS.md`, `GEMINI.md`도 직접 고치지 않고 같은 방식으로 요청한다.
- 초안 생성 파이프라인이 붙기 전까지 화면·API는 `tests/fixtures/mock_response.json`(Verifier 통과 1건 + 경고 1건)을 `schemas.DraftResponse`로 읽어 개발한다. mock의 `[MOCK]` 문장은 실제 내용이 아니다.

## 테스트
- pytest는 `fingraph_test` DB만 쓴다. `tests/conftest.py`가 `POSTGRES_DB`를 `fingraph_test`로 바꾸고, 이름이 `_test`로 끝나지 않으면 바로 멈춘다.
- DB가 필요한 테스트는 `@pytest.mark.integration`을 붙이고 `db_conn` 픽스처만 쓴다. 테스트에서 `.env`의 DB에 직접 접속하지 않는다.
- 단위 테스트는 네트워크 없이 돈다. 실행: `pytest`(단위), `pytest -m integration`(DB·Ollama 필요). Streamlit 화면은 TDD 대상이 아니고 실행해서 확인하는 스모크 체크로 충분하다.

## 꼭 지킬 도메인 규칙 (SPEC 8장, 10장, 11장)
- 화면·API는 숫자를 계산하거나 바꾸지 않는다. 실적표와 수치는 서버가 준 `output_md`·리포트를 그대로 보여준다.
- `POST /feedback`은 `model_id`·`prompt_version`을 클라이언트에서 받지 않고 `drafts`에서 `draft_id`로 조회해 기록한다.
- live 생성은 `X-Access-Code` 헤더와 일일 상한(`call_quota`)을 확인한다. 상한 값은 `configs/app.yaml`에 두도록 요청한다(직접 하드코딩 금지).
- 가상 메모 출처에는 "가상" 배지를 붙인다. 추정치·목표주가·투자의견을 화면에 만들지 않는다.
- 회사명·증권사명을 코드·테스트에 넣지 않는다. 회사명은 DB·`configs/*.yaml`에서 읽는다.
- 에러 메시지·화면에 키나 내부 경로를 노출하지 않는다. 비밀값(.env)은 읽기만 하고 출력·커밋하지 않는다. SQL은 파라미터 바인딩만 쓴다.

## 커밋
- 메시지는 Phase 번호로 시작한다: `Phase 6 feat: ...`. 본문에 실행한 테스트 결과 한 줄과 CLAUDE.md 도메인 불변식 5가지 확인 결과("불변식 5/5 확인" 또는 걸린 항목)를 적는다.
- 머지는 Claude가 diff 리뷰 후 한다. 머지 후 전체 pytest가 통과해야 다음 단계로 간다.
