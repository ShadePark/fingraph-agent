# ECC에서 가져온 Claude Code 설정

출처: https://github.com/affaan-m/everything-claude-code (커밋 831f8b4, MIT License, ECC_LICENSE 참고)

## 설치
이 폴더의 `.claude/`와 `CLAUDE.md`를 fingraph-agent 저장소 루트에 복사한다.
저장소에 CLAUDE.md가 이미 있으면 내용을 합친다.

## 가져온 것
| 종류 | 이름 | 이유 |
| --- | --- | --- |
| 스킬 | python-testing | Phase마다 pytest 실행, 숫자 로직 단위 테스트 |
| 스킬 | fastapi-patterns | api/main.py, Pydantic v2 응답 스키마 |
| 스킬 | postgres-patterns | 재무 테이블·pgvector 스키마, 증감률 SQL |
| 스킬 | verification-loop | Phase 끝 테스트·린트·비밀값 검사 후 커밋 |
| 에이전트 | python-reviewer | 코드 리뷰 |
| 에이전트 | database-reviewer | 스키마·SQL 리뷰 |
| 에이전트 | rag-pipeline-reviewer | KG+RAG 검색 경로, as_of 누수 점검 |
| 에이전트 | silent-failure-hunter | "미기재"·status=F 대체가 조용히 숨는지 점검 |
| 규칙 | rules/*.md | ECC common·python 규칙을 이 프로젝트에 맞게 줄여 다시 씀 |

## 수정한 점
- 각 스킬·에이전트 상단에 "FinGraph 프로젝트 메모"를 넣었다(원 단위 bigint, RLS 제외, RAGAS 설치 금지, 80% 커버리지 하한 제외 등).
- verification-loop의 Throng(외부 캐시 도구) 섹션은 뺐다.
- 규칙은 원문을 그대로 쓰지 않고 필요한 항목만 한국어로 다시 썼다.

## 일부러 뺀 것
eval-harness·agent-eval(코딩 에이전트 평가용이라 SPEC 9장 2×2 평가와 다름), tdd-workflow(80% 강제), docker-patterns·deployment-patterns(ECC 자체 설치 하네스 내용이 섞임, compose가 단순함), regex-vs-llm-structured-text(LLM 검증 단계가 "수치는 LLM이 다루지 않는다" 원칙과 충돌), hooks·commands·install.sh(전역 설정을 바꿈), 그 외 다른 언어·도메인 스킬.

## 마감용 경량화 (12-20 추가)
- 훅은 하나도 가져오지 않았다(GateGuard 포함). `.claude/settings.json`도 만들지 않았다. ECC 플러그인이나 install.sh로 전역 설치했다면 훅이 켜져 있을 수 있으니 이 폴더만 쓰는 편이 가볍다.
- 규칙은 다른 언어 묶음 없이 Python용 3개 파일만 두었다(ECC common·python에서 필요한 항목만 추림).
- CLAUDE.md 맨 위에 "규칙이 충돌하면 SPEC.md 최우선, 플래너로 재설계 금지"를 넣었다. 플래너 에이전트와 /plan 명령은 가져오지 않았다.
- TDD는 정형 계산·Verifier·as_of 필터에만 쓰고, scripts/·ui/·배포는 스모크 체크만 한다. 커버리지 하한 없음.

## 추가 스킬 (12-20 추가)
| 이름 | 처리 | 이유 |
| --- | --- | --- |
| Karpathy Guidelines (multica-ai/andrej-karpathy-skills@2c60614, MIT) | CLAUDE.md "작업 태도"에 4개 원칙을 요약해 넣음 | 추측 금지·과설계 금지·요청 밖 수정 금지가 SPEC 10장과 같은 방향. 별도 파일로 두면 컨텍스트만 늘어남 |
| handoff (mattpocock/skills@6634aff, MIT, HANDOFF_LICENSE) | `.claude/skills/handoff/` 추가, 프로젝트 메모 붙임 | 세션·CLI 교체 시 Phase·커밋·테스트 결과 전달. 직접 `/handoff`로만 호출됨 |
| pdf (anthropics/skills) | 가져오지 않음 | 이 Claude 환경에 같은 pdf 스킬이 이미 있음. 포트폴리오 PDF는 코드 저장소가 아니라 대화에서 만듦 |
| humanizer (blader/humanizer) | 가져오지 않음 | 영어 문장 전용 패턴이고 코드 저장소에 둘 이유가 없음. 자소서·PDF 문장 다듬기는 기존 jasoseo 스킬(내 수정본 문체 학습)과 겹침 |

## 도메인 규칙 (12-20 추가)
CLAUDE.md에 "금융 도메인 불변식 5가지(커밋 전 점검)"와 "트러블슈팅 자동 기록(4줄 형식)"을 넣었고, verification-loop 보고서에 Domain 줄을 추가했다.
