# 보안·커밋 규칙

## 커밋 전 확인
- 비밀값 하드코딩 없음(DART API 키, AWS 키, Neo4j 비밀번호). `.env`는 커밋하지 않고 `.env.example`에 키 이름만 둔다.
- SQL은 파라미터 바인딩만. f-string SQL 금지. Cypher도 파라미터로 넘긴다.
- 필수 비밀값은 시작 시 존재를 확인하고 없으면 명확한 에러로 멈춘다.
- 에러 메시지·Streamlit 화면에 키나 내부 경로를 노출하지 않는다.
- 비밀값이 노출됐다면 즉시 멈추고 사용자에게 알린다(키 교체 필요).

## 커밋 메시지
`<type>: <설명>` 형식. type은 feat, fix, refactor, docs, test, chore, perf, ci.
Phase 단위로 커밋하고 본문에 실행한 테스트 결과를 한 줄 적는다.

## 문제 기록
실제로 막혔다가 고친 문제는 해결 커밋과 함께 docs/troubleshooting.md에 문제-원인-해결-결과 4줄로 남긴다(형식은 CLAUDE.md). 겪지 않은 문제는 쓰지 않는다.
