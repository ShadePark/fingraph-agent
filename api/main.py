"""FastAPI 진입점. /health와 mock 기반 초안·피드백 라우터를 연결한다."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import psycopg
import requests
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from api.mock_service import MockDraftService
from api.router import router as drafts_router
from fingraph.config import db_params, load_analysts, load_app_config, require_env, warn_if_unset

log = logging.getLogger(__name__)

TIMEOUT_S = 3
OK = "ok"
ERROR = "error"
NOT_CONFIGURED = "미설정"  # Neo4j Aura는 Phase 3에서 연결


def check_db(params: dict[str, str]) -> str:
    """접속 + pgvector 확장이 있는지(schema.sql이 적용됐는지) 확인."""
    try:
        with psycopg.connect(**params, connect_timeout=TIMEOUT_S) as conn:
            row = conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'").fetchone()
    except psycopg.Error as e:
        log.warning("DB 확인 실패: %s", type(e).__name__)
        return ERROR
    if row is None:
        log.warning("DB에 vector 확장 없음: schema.sql 미적용")
        return ERROR
    return OK


def check_ollama(host: str, model: str) -> str:
    """/api/tags 응답의 models[].name에 임베딩 모델이 있는지 확인 (실측 필드: models, name)."""
    try:
        resp = requests.get(f"{host.rstrip('/')}/api/tags", timeout=TIMEOUT_S)
        resp.raise_for_status()
        names = {m["name"] for m in resp.json()["models"]}
    except (requests.RequestException, ValueError, KeyError, TypeError) as e:
        log.warning("Ollama 확인 실패: %s", type(e).__name__)
        return ERROR
    if model not in names and f"{model}:latest" not in names:
        log.warning("Ollama에 모델 %s 없음", model)
        return ERROR
    return OK


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    load_dotenv()
    app.state.config = load_app_config()
    app.state.analysts = load_analysts()
    app.state.mock_service = MockDraftService()
    app.state.db_params = db_params()
    app.state.ollama_host = require_env("OLLAMA_HOST")
    warn_if_unset("DEMO_ACCESS_CODE", "live 생성 요청은 모두 거부됨")
    yield


app = FastAPI(title="FinGraph-Agent", lifespan=lifespan)
app.include_router(drafts_router)


@app.get("/health")
def health() -> JSONResponse:
    checks = {
        "db": check_db(app.state.db_params),
        "ollama": check_ollama(app.state.ollama_host, app.state.config.embed.model),
        "neo4j": NOT_CONFIGURED,
    }
    healthy = checks["db"] == OK and checks["ollama"] == OK
    return JSONResponse(status_code=200 if healthy else 503, content={"status": OK if healthy else ERROR, **checks})
