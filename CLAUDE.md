# FinGraph-Agent

기준 문서는 `SPEC.md`다. 작업 전 끝까지 읽고, 10장 "하지 말 것"을 지킨다.

**규칙이 충돌하면 ECC 기본 가이드보다 루트의 SPEC.md를 최우선 기준으로 따른다.** 설계는 SPEC.md로 확정됐다. 플래너 에이전트나 `/plan` 류 명령으로 다시 기획·재설계하지 않고, 범위를 늘리는 제안은 구현하지 말고 사용자에게 먼저 묻는다.

## 핵심 원칙
- 숫자를 지어내지 않는다. 증감률은 SQL, 실적표는 코드가 그린다. LLM은 Signal·Key·Step과 맥락 문장만 쓴다.
- 외부 API(OpenDART, Bedrock, Ollama)는 코드를 짜기 전에 실제 응답을 찍어 필드명을 확인한다.
- 값이 없으면 "미기재"로 두고 사용자에게 알린다.
- Phase 시작 전 할 일 3줄 요약, 끝나면 테스트 실행 결과를 보여주고 커밋한다.

## 병렬 작업 (Codex=knowledge `AGENTS.md`, Antigravity=ui·api `GEMINI.md`)
- **작업을 시작할 때마다 `docs/contract_requests.md`를 먼저 읽고** `대기` 요청을 처리한 뒤 상태를 `반영 (커밋 해시)` 또는 `거절 (이유)`로 바꾼다.
- 계약 파일 6개는 Claude만 고친다: `src/fingraph/db/repo.py`(get_quarterly 시그니처), `src/fingraph/llm/llm_client.py`, `src/fingraph/schemas.py`, `tests/fixtures/mock_response.json`, `src/fingraph/db/schema.sql`, `src/fingraph/config.py`. 바꾸면 `tests/test_contracts.py`도 맞춘다.
- pytest는 `fingraph_test` DB만 쓴다(`tests/conftest.py`가 이름이 `_test`로 끝나지 않으면 멈춘다).
- **머지 규칙**: 다른 브랜치를 머지하기 전에 diff를 리뷰한다. knowledge 브랜치는 `rag-pipeline-reviewer`, ui·api 브랜치는 `python-reviewer`. 머지 후 전체 pytest(`pytest`와 `pytest -m integration`)가 통과해야 다음 단계로 간다.

## 금융 도메인 불변식 (커밋 전마다 점검)
커밋 전에 바뀐 코드에 대해 아래 5가지를 확인하고, 커밋 메시지 본문에 "불변식 5/5 확인" 또는 걸린 항목을 적는다.
1. **CFS/OFS 혼용 금지**: 한 계산(특히 4분기 = 연간 − 3분기 누적) 안에서 연결과 별도가 섞이지 않는다. 별도를 쓰면 `basis`와 출처 줄에 "별도 기준"이 남는다.
2. **as_of 필터 누락 금지**: 재무·공시 청크·메모·KG를 읽는 모든 쿼리에 `as_of` 이하 조건이 있다. 미래 문서가 검색 결과에 들어가지 않는다.
3. **흑전·적전·적지 분기**: 이전 값이나 현재 값이 0 이하일 때 증감률(%)을 내지 않고 흑자전환·적자전환·적자지속으로 표시한다. 0으로 나누는 경로가 없다.
4. **원 단위 연산, 표시만 십억원**: 계산과 저장은 원 단위 정수다. 십억원 변환과 반올림은 render 단계에서 한 번만 한다.
5. **증권사·회사명 하드코딩 금지**: 코드·프롬프트·테스트에 특정 증권사명이 없다. 회사명은 configs/*.yaml에만 있다. (점검 예: `git grep -nE "SK증권|HR자산운용" -- src api ui eval`)

## main 커밋·push (2026-12-22 사용자 승인)
- 작업이 끝나고 pytest와 ruff가 통과하면 커밋한 뒤 `origin main`에 push한다.
- push 전에 새 커밋(`origin/main..main`)에 비밀값, `.env`, 개인 정보가 없는지 확인한다.
- force push, 커밋 기록 수정, 원격 브랜치 삭제, 저장소 공개 설정 변경은 하지 않는다.
- `feat/*`, `exp/*` 브랜치는 사용자가 말할 때만 push한다.
- 사용자가 "push는 하지 마"라고 하면 그 말이 우선한다.
- push가 거절되거나 로그인이 필요하면 우회하지 말고 알린다.

## 트러블슈팅 자동 기록
Phase 2~5에서 실제로 막혔다가 해결한 문제가 생기면, 해결 커밋과 같은 커밋에 `docs/troubleshooting.md`에 아래 4줄을 추가한다.
```
### YYYY-MM-DD 제목 (Phase N)
- 문제: 관찰된 증상 (에러 메시지·잘못된 값 그대로)
- 원인: 확인한 원인
- 해결: 바꾼 코드·규칙 (커밋 해시)
- 결과: 해결 후 측정한 결과 (테스트 건수, 오탐 건수 등 실제 값만)
```
겪지 않은 문제, 측정하지 않은 결과는 쓰지 않는다. 결과를 아직 측정하지 않았으면 "결과: 미측정"으로 둔다.

## 작업 태도 (Karpathy Guidelines 요약, multica-ai/andrej-karpathy-skills, MIT)
- **추측하지 않는다.** 가정은 밝히고, 해석이 여러 개면 고르지 말고 묻는다. API 필드명은 실제 응답을 보고 쓴다.
- **최소 코드.** 요청 밖 기능, 한 번만 쓰는 추상화, 요청하지 않은 설정값을 만들지 않는다. 200줄이 50줄로 될 수 있으면 다시 쓴다.
- **필요한 곳만 고친다.** 주변 코드·주석·포맷을 "개선"하지 않는다. 관련 없는 죽은 코드는 지우지 말고 알린다. 내 변경으로 안 쓰이게 된 import·함수만 정리한다.
- **검증 가능한 목표로 바꾼다.** 여러 단계 작업은 "단계 → 확인 방법" 형태로 짧게 계획하고, 확인될 때까지 반복한다.

## 테스트 범위
- TDD(실패 테스트 먼저)는 정형 계산(증감률, 흑전·적전·적지, 4분기 차감, 단위 변환), Verifier, as_of 필터에만 쓴다.
- Phase 0 사전 점검 스크립트(scripts/), Streamlit 화면(ui/), 배포 설정은 TDD·커버리지 대상이 아니다. 한 번 실행해 동작을 확인하는 스모크 체크로 충분하다.
- 커버리지 하한(80%)은 적용하지 않는다.

## 규칙·스킬·리뷰어 (ECC에서 골라 맞춤, `.claude/` 아래)
- 규칙: `.claude/rules/` (python-style, testing, security-git). 자동 적용된다.
- 스킬: `python-testing`, `fastapi-patterns`, `postgres-patterns`, `verification-loop`.
- Phase 끝 체크: `verification-loop` 스킬로 ruff·pytest·비밀값 검사, 위 도메인 불변식 5가지 확인 후 커밋.
- 세션 넘기기: `/handoff` (새 세션·다른 CLI로 넘길 때 직접 호출).
- 리뷰 서브에이전트(필요할 때 호출):
  - `python-reviewer`: Phase 끝 코드 리뷰
  - `database-reviewer`: db/schema.sql, 증감률 SQL 작성·수정 후
  - `rag-pipeline-reviewer`: kg/, embed/, agent/ 검색 경로 수정 후
  - `silent-failure-hunter`: ingest/, verify/ 작성 후
- 각 파일 상단의 "FinGraph 프로젝트 메모"가 ECC 원문보다 우선하고, SPEC.md가 그 둘보다 우선한다.
