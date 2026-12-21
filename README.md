# FinGraph-Agent

OpenDART 공개 공시로 반도체 종목의 실적 코멘트 초안을 만드는 리서치 보조 에이전트. 수치는 SQL과 코드가 계산하고, LLM은 문장만 쓴다. (작성 중)

## 평가 범위

- 한미반도체(042700)는 잠정실적 공시에 지배순이익 행이 없어 평가 문항에서 순이익을 뺀다(4분기 잠정실적이 모두 있는 장비 후보가 한미반도체·원익IPS 둘뿐이라 다른 종목으로 바꿀 수 없었다).
- 한미반도체 1Q26은 잠정실적과 분기보고서가 같은 날(2026-05-15) 접수돼 as_of 기본값에서 확정값이 나온다. 이 문항도 매출·영업이익만 평가하고 순이익은 뺀다.
- 2-hop 정답은 KG 적재가 먼저 커밋된 뒤, 메모 원문(가상 메모 3건)만 보고 손으로 썼다(추출 결과·KG는 보지 않음). 시스템과 정답을 같은 팀이 만든 점은 평가의 한계다(docs/eval_io.md 6절).

## 테스트 데이터

- `tests/fixtures/`는 OpenDART 공개 공시 원문(잠정실적 HTML)과 API 응답(재무 JSON, 손익 행만 남김)을 그대로 쓴다.

## 로컬 실행 (Windows, Git Bash 기준)

```bash
cp .env.example .env                     # 값은 직접 채운다. .env는 커밋하지 않는다
docker compose up -d --build             # postgres(pgvector), ollama(bge-m3), api(:8000)
PYTHONPATH=src python -m fingraph.ingest.dart_ingest --from-year 2024 --end 2026-12-21   # DART 적재

# Streamlit용 FastAPI는 8011로 따로 띄운다 (Docker api가 8000을 쓰고, Docker 이미지에는 mock 초안 파일이 없다)
PYTHONPATH=src python -m uvicorn api.main:app --port 8011

# Windows에서는 PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python이 필요하다
API_BASE_URL=http://localhost:8011 PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python PYTHONPATH="src;." \
  python -m streamlit run ui/app.py
```

테스트: `pytest`(단위), `pytest -m integration`(DB 필요). 테스트는 `fingraph_test` DB만 쓴다.
