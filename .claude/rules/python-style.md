---
paths:
  - "**/*.py"
---
# Python 코딩 규칙 (ECC rules/common·python에서 골라 FinGraph에 맞춤)

- PEP 8, 모든 함수 시그니처에 타입 힌트. 포맷·린트는 ruff(ruff format 포함) 하나로 통일한다.
- 파싱 결과·재무 값·Verifier 결과는 `@dataclass(frozen=True)` 또는 Pydantic 모델로 다루고, 제자리 수정 대신 새 객체를 만든다.
- 파일 200~400줄, 함수 50줄 안팎. 중첩은 4단계 이하로, early return을 쓴다.
- 임계값(허용 오차, 재생성 횟수 2, 데모 상한)은 상수나 configs/app.yaml에 둔다. 매직 넘버 금지.
- 회사명은 코드에 넣지 않는다. configs/analysts/*.yaml로만 바꾼다.
- 예외를 삼키지 않는다. `except: pass`, 실패를 빈 리스트·0으로 바꾸는 코드는 금지. 대체값을 쓸 때는 로그와 상태값(예: status='F', "미기재")을 남긴다.
- 외부 데이터(DART 응답, 공시 원문, 메모, LLM 출력)는 경계에서 스키마로 검증한다.
- 인터페이스는 실제 필요할 때만 만든다(YAGNI). 예외: SPEC이 정한 LLM 공통 인터페이스(Bedrock·Qwen 교체).
- `print` 대신 `logging`. 로그에 API 키·.env 값을 남기지 않는다.

출처: affaan-m/everything-claude-code rules (MIT). 원문의 80% 커버리지·TDD 의무·E2E 필수·CSRF/JWT 항목은 마감 일정과 데모 범위에 맞지 않아 뺐다.
