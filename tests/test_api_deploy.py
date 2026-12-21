"""Phase 7 운영 배포 파일(compose override·스크립트·문서) 정적 검증 단위 테스트."""

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_prod_compose_raw() -> dict:
    path = REPO_ROOT / "deploy" / "docker-compose.prod.yml"
    # PyYAML 기본 로더는 !override 태그를 모르므로 태그만 제거해 구조를 읽는다
    cleaned = path.read_text(encoding="utf-8").replace("!override", "")
    return yaml.safe_load(cleaned)


def test_ec2_spec_uses_t3_medium_and_4gb_swap_everywhere():
    targets = [
        REPO_ROOT / "deploy" / "ec2_bootstrap.sh",
        REPO_ROOT / "deploy" / "docker-compose.prod.yml",
        REPO_ROOT / "docs" / "deploy.md",
        REPO_ROOT / "README.md",
    ]
    forbidden = re.compile(r"t3\.small|2GB 스왑|SWAP_SIZE_GB=2")

    for path in targets:
        text = path.read_text(encoding="utf-8")
        assert not forbidden.search(text), f"{path.name}에 이전 사양 표기가 남아 있음"
        assert "t3.medium" in text


def test_prod_compose_enables_bge_m3_ollama_and_removes_ui_bind_mount():
    data = _load_prod_compose_raw()
    services = data["services"]

    assert "profiles" not in services.get("ollama", {})
    assert "ollama-pull" not in services or "profiles" not in services["ollama-pull"]
    assert services["api"]["environment"]["OLLAMA_HOST"] == "http://ollama:11434"
    assert "ollama-pull" in services["api"]["depends_on"]
    assert "postgres" in services["api"]["depends_on"]
    assert "AWS_ACCESS_KEY_ID" not in services["api"]["environment"]
    assert "AWS_SECRET_ACCESS_KEY" not in services["api"]["environment"]

    ui = services["ui"]
    assert ui["ports"] == ["80:8501"]
    assert "volumes" not in ui


def test_backup_script_does_not_source_or_eval_dotenv():
    script = (REPO_ROOT / "deploy" / "backup_drafts_to_s3.sh").read_text(encoding="utf-8")

    assert not re.search(r"(?m)^\s*(source|\.)\s+['\"]?(\.?/?\$?\{?ENV_FILE|\.env)", script)
    assert not re.search(r"(?m)^\s*eval\b", script)
    assert "read_env_key" in script


def test_ec2_bootstrap_verifies_aws_cli_official_pgp_signature():
    script = (REPO_ROOT / "deploy" / "ec2_bootstrap.sh").read_text(encoding="utf-8")

    assert "FB5DB77FD5C118B80511ADA8A6310ACC4672475C" in script
    assert ".sig" in script
    assert "gpg --batch --verify" in script
