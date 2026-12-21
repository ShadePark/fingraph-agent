---
paths:
  - "**/*.py"
---
# 테스트 규칙

- pytest. 마커: `unit`(기본), `integration`(실제 DB·DART·LLM 호출). 단위 테스트는 네트워크 없이 돈다.
- 반드시 테스트할 것: 증감률 계산, 흑전·적전·적지 판정, 4분기 = 연간 − 3분기 누적, 십억원 변환·반올림, as_of 필터, Verifier 숫자 추출·허용 오차·화이트리스트, 실적표 렌더링.
- TDD(실패 테스트 먼저)는 정형 계산·Verifier·as_of 필터에만 쓴다.
- scripts/(Phase 0 사전 점검), ui/(Streamlit), 배포 설정은 TDD·커버리지 대상이 아니다. 실행해서 동작을 확인하는 스모크 체크만 한다.
- 커버리지 하한은 두지 않는다.
- 기대값은 실제 공시에서 확인한 값만 쓰고 접수번호를 주석에 남긴다. 지어낸 숫자로 테스트하지 않는다.
- 테스트를 고치기보다 구현을 고친다. 테스트가 틀렸다면 이유를 커밋 메시지에 적는다.
- AAA(Arrange-Act-Assert) 구조와 동작을 설명하는 이름(`test_turns_to_profit_when_prev_loss_and_curr_profit`).
- 상세 패턴: `python-testing` 스킬.
