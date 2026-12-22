# Antigravity 수정 목록 (feat/ui 머지 49beb1c 이후)

작성 2026-12-21. 사용자 결정과 머지 전 리뷰(python-reviewer) 결과다. 시작 전에 main을 feat/ui로 받는다(main에서 README·demo_script를 1분 영상으로 고쳤다). 끝나면 항목 번호를 커밋 메시지에 적고 Claude가 다시 리뷰한 뒤 머지한다.

## 1. EC2는 SPEC 12대로 t3.medium + 스왑 4GB (사용자 결정)

- 파일: `deploy/ec2_bootstrap.sh`(`SWAP_SIZE_GB=2` → `4`, 머리 주석), `deploy/docker-compose.prod.yml`(머리 주석의 t3.small), `docs/deploy.md`(3행·52행 근처), `README.md`(2절 "Ubuntu `t3.small`", "2GB 스왑")
- 확인: `git grep -n "t3.small\|2GB 스왑\|SWAP_SIZE_GB=2"`가 아무것도 찾지 않는다.

## 2. 운영 compose에 Ollama를 넣되 bge-m3만, 생성은 Bedrock (사용자 결정)

- 이유: 실제 검색기(`VectorSearch(conn, OllamaEmbedder())`)는 질의 임베딩에 bge-m3가 필요하다. 지금 `OLLAMA_HOST: ""`이면 live 생성이 항상 503이다. SPEC 12도 EC2에 bge-m3용 ollama를 둔다.
- 파일: `deploy/docker-compose.prod.yml`
  - `ollama`·`ollama-pull`의 `profiles: ["local-ollama"]`를 없애 기본 기동 대상에 넣는다. `ollama-pull`은 기본 compose처럼 `bge-m3`만 받는다. Qwen(qwen2.5:7b)은 받지 않는다.
  - `api`의 `OLLAMA_HOST`를 `http://ollama:11434`로, `depends_on`에 `ollama-pull: service_completed_successfully`를 되살린다.
  - 생성 모델은 그대로 `configs/app.yaml`의 `llm.provider: bedrock`(AWS 자격 증명은 EC2 IAM 역할).
- `docs/deploy.md`·README 운영 절의 "Ollama 미사용" 설명과 `/health`의 "ollama 미설정 200" 설명을 함께 고친다.
- 확인: 로컬에서 `docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml config --quiet`가 통과하고(값 출력 금지), 운영 구성으로 띄운 api의 `/health`가 `ollama: ok`.

## 3. 계약 요청 4번: 같은 분기에서 다른 캐시 초안을 고르면 실시간 결과 우선 상태 해제

- 파일: `ui/app.py`(`_LIVE_RESULT_KEY`, `_render_live_controls`, `live_draft`가 `selected_preset`보다 앞서는 부분)
- 고칠 방향: 상태 키에 선택한 초안의 `draft_id`를 넣거나, `초안 시나리오 선택` 라디오가 바뀌면 `_LIVE_RESULT_KEY`를 지운다.
- 확인: 같은 (analyst, stock, fy, q)에서 실시간 생성 후 다른 시나리오를 고르면 그 시나리오가 보이는 단위 테스트.

## 4. 근거 SQL 통합 테스트 (db_conn, fingraph_test DB)

- 파일: `tests/test_api_pipeline.py`에 `@pytest.mark.integration` 테스트 추가(`tests/conftest.py`의 `db_conn` 픽스처만 사용)
- 검증할 것: (chunk_id, doc_id) 쌍 매칭(chunk_id는 같고 doc_id가 다른 행은 본문을 붙이지 않음), `doc_date <= as_of`, 기준일 이후 청크 제외, 못 찾은 청크의 "원문 없음" 표시(사용자 결정으로 유지), `kg_evidence`에서 기준일 이후 관계가 든 경로 제외.
- 확인: `pytest -m integration`에 새 테스트가 포함되어 통과.

## 5. nit 3건

1. `deploy/docker-compose.prod.yml`의 `./ui:/app/ui:ro` 마운트와 "COPY 반영 전에도 동작" 주석 삭제(main Dockerfile에 `COPY ui ./ui` 반영됨, 270cf84).
2. `deploy/backup_drafts_to_s3.sh`가 `source .env`로 `.env`를 셸 코드로 실행하지 않게 한다. 필요한 키만 안전하게 읽는다(값에 `$`·공백·`;`이 있어도 실행되지 않게).
3. `deploy/ec2_bootstrap.sh`의 AWS CLI v2 설치에 서명 검증을 넣는다(공식 PGP 서명 확인) 또는 서명이 확인되는 설치 경로를 쓴다.
