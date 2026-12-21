"""계약 파일 (Claude만 수정, 변경은 docs/contract_requests.md로 요청).

configs/*.yaml 로더, 필수 환경변수 확인, DB 접속 인자. 외부 입력이므로 경계에서 Pydantic으로 검증한다.
"""

import logging
import os
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

log = logging.getLogger(__name__)

CONFIG_DIR = Path("configs")

StockCode = Annotated[str, StringConstraints(pattern=r"^\d{6}$")]


class ConfigError(RuntimeError):
    """설정 파일이나 환경변수가 없거나 형식이 틀림. 시작 시 바로 멈춘다."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class BedrockConfig(_Frozen):
    model_id: str | None  # Phase 0 preflight로 콘솔에서 확인한 값만 넣는다


class OllamaLLMConfig(_Frozen):
    model: str
    num_ctx: int = Field(gt=0)


class LLMConfig(_Frozen):
    provider: Literal["bedrock", "ollama"]
    bedrock: BedrockConfig
    ollama: OllamaLLMConfig


class EmbedConfig(_Frozen):
    model: str
    dim: int = Field(gt=0)


class DemoConfig(_Frozen):
    daily_cap: int = Field(gt=0)  # live 생성 하루 호출 상한. 과금은 이 값이 실제로 막는다 (SPEC 12)


class AppConfig(_Frozen):
    llm: LLMConfig
    embed: EmbedConfig
    demo: DemoConfig


class Retrieval(_Frozen):
    chunks_top_k: int = Field(gt=0)
    kg_limit: int = Field(gt=0)


class AnalystProfile(_Frozen):
    analyst_id: str
    coverage: tuple[StockCode, ...] = Field(min_length=1)
    template_style: Literal["signal_key_step"]
    focus_kpis: tuple[str, ...]
    tone: str
    disclaimer: str
    banned_terms: tuple[str, ...] = Field(min_length=1)
    retrieval: Retrieval


def _read_yaml(path: Path) -> object:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise ConfigError(f"{path.name} 읽기 실패: {type(e).__name__}") from e


def load_app_config(config_dir: Path = CONFIG_DIR) -> AppConfig:
    path = config_dir / "app.yaml"
    try:
        return AppConfig.model_validate(_read_yaml(path))
    except ValidationError as e:
        raise ConfigError(f"{path.name} 형식 오류:\n{e}") from e


def load_analysts(config_dir: Path = CONFIG_DIR) -> dict[str, AnalystProfile]:
    """analysts/*.yaml 전부. analyst_id는 파일명과 같고, 한 종목은 한 설정에만 있어야 한다."""
    paths = sorted((config_dir / "analysts").glob("*.yaml"))
    if not paths:
        raise ConfigError("analysts/*.yaml 없음")

    profiles: dict[str, AnalystProfile] = {}
    owner: dict[str, str] = {}
    for path in paths:
        try:
            profile = AnalystProfile.model_validate(_read_yaml(path))
        except ValidationError as e:
            raise ConfigError(f"{path.name} 형식 오류:\n{e}") from e
        if profile.analyst_id != path.stem:
            raise ConfigError(f"{path.name}: analyst_id '{profile.analyst_id}'가 파일명과 다름")
        for code in profile.coverage:
            if code in owner:
                raise ConfigError(f"종목 {code}가 {owner[code]}와 {profile.analyst_id}에 중복")
            owner[code] = profile.analyst_id
        profiles[profile.analyst_id] = profile
    return profiles


def require_env(name: str) -> str:
    """필수 비밀값·접속 정보. 없으면 이름만 알리고 멈춘다(값은 메시지에 넣지 않는다)."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"환경변수 {name} 없음 (.env 확인)")
    return value


def warn_if_unset(name: str, effect: str) -> bool:
    """선택 환경변수. 없으면 시작 시 이름과 영향만 경고로 남긴다(값은 로그에 넣지 않는다)."""
    if os.environ.get(name, "").strip():
        return True
    log.warning("환경변수 %s 없음 → %s (.env 확인)", name, effect)
    return False


def db_params() -> dict[str, str]:
    """psycopg.connect 인자. 비밀번호를 URL에 넣지 않는다(특수문자 이스케이프 문제 없음)."""
    return {
        "host": os.environ.get("POSTGRES_HOST", "localhost"),
        "user": require_env("POSTGRES_USER"),
        "password": require_env("POSTGRES_PASSWORD"),
        "dbname": require_env("POSTGRES_DB"),
    }
