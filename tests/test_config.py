from pathlib import Path

import pytest

from fingraph.config import ConfigError, load_analysts, load_app_config, require_env, warn_if_unset

pytestmark = pytest.mark.unit

PROFILE = """\
analyst_id: {analyst_id}
coverage: {coverage}
template_style: signal_key_step
focus_kpis: [영업이익률]
tone: "짧은 단문"
disclaimer: "AI 초안"
banned_terms: [목표주가]
retrieval: {{chunks_top_k: 6, kg_limit: 20}}
"""


def write_profile(root: Path, analyst_id: str, coverage: str) -> None:
    (root / "analysts").mkdir(exist_ok=True)
    text = PROFILE.format(analyst_id=analyst_id, coverage=coverage)
    (root / "analysts" / f"{analyst_id}.yaml").write_text(text, encoding="utf-8")


def test_repo_configs_load_with_five_stocks_split_between_two_analysts():
    app = load_app_config()
    analysts = load_analysts()

    assert app.embed.dim == 1024
    assert app.demo.daily_cap == 20
    assert set(analysts) == {"memory", "equipment"}
    assert sum(len(p.coverage) for p in analysts.values()) == 5


def test_rejects_stock_listed_in_two_analysts(tmp_path):
    write_profile(tmp_path, "a", '["000001", "000002"]')
    write_profile(tmp_path, "b", '["000002"]')

    with pytest.raises(ConfigError, match="000002"):
        load_analysts(tmp_path)


def test_rejects_unquoted_stock_code_that_yaml_reads_as_number(tmp_path):
    write_profile(tmp_path, "a", "[000660]")  # YAML 1.1은 0으로 시작하는 0~7 숫자를 8진수로 읽는다

    with pytest.raises(ConfigError, match="a.yaml"):
        load_analysts(tmp_path)


def test_rejects_analyst_id_different_from_filename(tmp_path):
    write_profile(tmp_path, "a", '["000001"]')
    (tmp_path / "analysts" / "a.yaml").rename(tmp_path / "analysts" / "b.yaml")

    with pytest.raises(ConfigError, match="파일명"):
        load_analysts(tmp_path)


def test_rejects_empty_analysts_dir(tmp_path):
    with pytest.raises(ConfigError):
        load_analysts(tmp_path)


def test_require_env_names_missing_key_without_value(monkeypatch):
    monkeypatch.setenv("FINGRAPH_TEST_KEY", "  ")

    with pytest.raises(ConfigError, match="FINGRAPH_TEST_KEY"):
        require_env("FINGRAPH_TEST_KEY")


def test_rejects_non_positive_daily_cap(tmp_path):
    text = (Path("configs") / "app.yaml").read_text(encoding="utf-8").replace("daily_cap: 20", "daily_cap: 0")
    (tmp_path / "app.yaml").write_text(text, encoding="utf-8")

    with pytest.raises(ConfigError, match="daily_cap"):
        load_app_config(tmp_path)


def test_warn_if_unset_logs_name_only_when_missing(monkeypatch, caplog):
    monkeypatch.delenv("FINGRAPH_OPTIONAL_KEY", raising=False)

    with caplog.at_level("WARNING", logger="fingraph.config"):
        present = warn_if_unset("FINGRAPH_OPTIONAL_KEY", "live 생성 비활성")

    assert present is False
    assert "FINGRAPH_OPTIONAL_KEY" in caplog.text


def test_warn_if_unset_is_silent_and_hides_value_when_set(monkeypatch, caplog):
    monkeypatch.setenv("FINGRAPH_OPTIONAL_KEY", "s3cret-value")

    with caplog.at_level("WARNING", logger="fingraph.config"):
        present = warn_if_unset("FINGRAPH_OPTIONAL_KEY", "live 생성 비활성")

    assert present is True
    assert caplog.text == ""
