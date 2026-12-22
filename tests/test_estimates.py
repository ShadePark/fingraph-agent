"""가상 추정치와 공시 원문 20261028800036(3Q26P) 비교. DB·검색기·LLM은 모두 모의 객체다."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pytest
from pydantic import TypeAdapter

from api.mock_service import MockDraftService
from eval import run_eval
from fingraph import estimates
from fingraph.agent import nodes
from fingraph.agent.graph import run_draft
from fingraph.config import load_analysts
from fingraph.ingest.prelim_parser import parse_prelim
from fingraph.schemas import DraftResponse, QuarterRow
from fingraph.verify.rules import VerifyContext, allowed_values, verify
from ui import app

pytestmark = pytest.mark.unit
FIX = Path(__file__).parent / "fixtures"
AS_OF = date(2026, 10, 28)
FLAG = "FINGRAPH_ESTIMATES_ENABLED"
SAMPLE = Path("data/estimates/SYN_estimates.csv")
SUMMARY = "[가상 추정치] 당사 추정치 대비 영업이익 4.2% 상회."


@pytest.fixture
def actual():
    p = parse_prelim((FIX / "prelim/20261028800036.html").read_text(encoding="utf-8"))
    return QuarterRow(
        fiscal_year=p.fiscal_year,
        quarter=p.quarter,
        status="P",
        available_at=AS_OF,
        basis=p.basis,
        revenue=p.revenue,
        op_income=p.op_income,
        net_income_ctl=p.net_income_ctl,
        rcept_no="20261028800036",
    )


@pytest.fixture
def sample(monkeypatch, tmp_path):
    monkeypatch.delenv(FLAG, raising=False)
    monkeypatch.setattr(estimates, "ESTIMATE_DIR", tmp_path)
    path = tmp_path / SAMPLE.name
    path.write_bytes(SAMPLE.read_bytes())
    return path


def test_as_of_inclusive_latest_matching_revision_only(sample, actual):
    header, row = sample.read_text(encoding="utf-8").splitlines()
    today = row.replace("2026-10-21", "2026-10-28").replace("80000000000000", "90000000000000")
    future = row.replace("2026-10-21", "2026-10-29")
    sample.write_text("\n".join([header, future, today, row]), encoding="utf-8")
    compare = estimates.comparison_for
    assert compare("memory", "000660", actual, AS_OF).summary == "[가상 추정치] 당사 추정치 대비 영업이익 7.4% 하회."
    assert compare("memory", "000660", actual, date(2026, 11, 1)).summary == SUMMARY
    assert compare("other", "000660", actual, AS_OF) is None
    assert compare("memory", "000661", actual, AS_OF) is None
    for change in ({"quarter": 2}, {"fiscal_year": 2025}, {"basis": "OFS"}):
        assert compare("memory", "000660", actual.model_copy(update=change), AS_OF) is None


@pytest.mark.parametrize(
    ("op", "label", "summary"),
    [
        ("0", "흑전", ""),
        ("", "미기재", ""),
        ("83333818000000", "0.0%", "부합"),
    ],
)
def test_no_misleading_percentage_or_direction(sample, actual, op, label, summary):
    sample.write_text(sample.read_text(encoding="utf-8").replace("80000000000000", op), encoding="utf-8")
    result = estimates.comparison_for("memory", "000660", actual, AS_OF)
    assert result.op_income.label() == label
    if summary:
        assert summary in result.summary
    else:
        assert not result.summary


def test_verifier_scopes_values_and_checks_direction_and_synthetic_label(sample, actual):
    comparison = estimates.comparison_for("memory", "000660", actual, AS_OF)
    ctx = VerifyContext([actual], 2026, 3, (), frozenset({actual.rcept_no}), (), comparison=comparison)
    allowed = allowed_values(ctx)
    for change in (comparison.revenue, comparison.op_income, comparison.net_income_ctl):
        assert (Decimal(str(change.pct)), True) in allowed["pct"]
    assert (Decimal(str(comparison.margin_pp)), True) in allowed["pp"]
    output = MockDraftService().list_drafts()[0].output
    assert not verify(output.model_copy(update={"signal": SUMMARY}), ctx)
    for wrong in (
        SUMMARY.replace("상회", "하회"),
        SUMMARY.replace("4.2", "4.6"),
        SUMMARY.replace("[가상 추정치] ", ""),
        "영업이익 QoQ 4.2% 증가.",
    ):
        assert any(e.rule == "number" for e in verify(output.model_copy(update={"signal": wrong}), ctx))


def test_mock_ui_marks_table_and_summary_without_changing_fixture(sample, monkeypatch):
    original = MockDraftService().list_drafts()
    assert original == TypeAdapter(tuple[DraftResponse, ...]).validate_json((FIX / "mock_response.json").read_bytes())
    monkeypatch.setenv(FLAG, "true")
    draft = MockDraftService().list_drafts()[0]
    assert SUMMARY in draft.output.signal and SUMMARY in draft.output_md
    assert "추정치·투자의견 미포함" not in draft.output_md
    assert "가상 추정치" in draft.output_md and "2026-10-21" in draft.output_md
    with patch.object(app, "st") as st:
        # 실적표 아래 TSV·CSV 버튼이 st.columns(2)를 풀어 쓰므로 열 개수만큼 돌려준다.
        st.columns.side_effect = lambda n: [MagicMock() for _ in range(n)]
        app._render_draft_section(draft)
        assert any(SUMMARY in c.args[0] for c in st.markdown.call_args_list)
        st.markdown.reset_mock()
        app._render_financial_table(draft)
        # 실적표 뒤에 DART 원문 링크 줄이 붙으므로 첫 markdown 호출이 실적표다.
        table = st.markdown.call_args_list[0].args[0]
    assert "가상 추정치" in table
    assert [line.split("|")[-2].strip() for line in table.splitlines() if line.startswith("|")] == [
        "추정치 대비(%)",
        "---:",
        "4.6%",
        "4.2%",
        "-0.3%p",
        "-1.2%",
    ]


def test_ambiguous_or_mislabeled_synthetic_data_rejected(sample, actual):
    header, row = sample.read_text(encoding="utf-8").splitlines()
    sample.write_text("\n".join([header, row, row]), encoding="utf-8")
    with pytest.raises(ValueError, match="중복"):
        estimates.comparison_for("memory", "000660", actual, AS_OF)
    sample.write_text("\n".join([header, row.replace("true", "false")]), encoding="utf-8")
    with pytest.raises(ValueError, match="가상"):
        estimates.comparison_for("memory", "000660", actual, AS_OF)


def test_malformed_amount_columns_are_not_silently_shifted(sample, actual):
    header, row = sample.read_text(encoding="utf-8").splitlines()
    sample.write_text(f"{header}\n{row},extra", encoding="utf-8")
    with pytest.raises(ValueError, match="열"):
        estimates.comparison_for("memory", "000660", actual, AS_OF)


def test_eval_always_disables_estimates(monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    draft = MockDraftService().list_drafts()[0]
    monkeypatch.setenv(FLAG, "true")
    for name in ("psycopg", "db_params", "open_driver", "make_client", "OllamaEmbedder"):
        monkeypatch.setattr(run_eval, name, MagicMock())
    item = run_eval.Question(id="sample", **draft.model_dump())
    run = Mock(
        return_value={
            "as_of": AS_OF,
            "draft_id": draft.draft_id,
            "model_id": "mock",
            "output": draft.output,
            "output_md": draft.output_md,
            "report": draft.verifier_report,
        }
    )
    monkeypatch.setattr(run_eval, "run_draft", run)
    run_eval._evaluate(item, "fingraph", "ollama")
    assert run.call_args.args[0].estimates_enabled is False


def test_graph_flag_future_cutoff_no_prompt_change_and_no_retry(sample, actual, monkeypatch):
    raw = MockDraftService().list_drafts()[0].output.model_copy(update={"signal": "영업이익 83,334십억원."})
    raw = raw.model_copy(update={"step": "추가 확인 필요.", "key": "공시에서 원인 확인 불가",
                                 "key_source_ids": [], "context": []})
    llm = Mock()
    answer = {"signal": raw.signal, "step": raw.step, "key": [], "context": []}
    llm.generate.return_value = Mock(parsed_json=answer, model_id="mock")
    monkeypatch.setattr(nodes, "get_company", Mock(return_value=("00164779", "발행사")))
    monkeypatch.setattr(nodes, "get_quarterly", Mock(return_value=[actual]))
    monkeypatch.setattr(nodes, "get_disclosures", Mock(return_value={actual.rcept_no: ("공시", AS_OF)}))
    save = Mock(return_value="mock")
    monkeypatch.setattr(nodes, "insert_draft", save)

    def run():
        deps = nodes.Deps(Mock(), llm, load_analysts(), Mock(return_value=[]), Mock(return_value=[]))
        return run_draft(deps, "memory", "000660", 2026, 3, AS_OF)

    with patch.object(nodes, "comparison_for", side_effect=AssertionError("disabled")):
        off = run()
    assert off["output"] == raw and "추정치 대비" not in off["output_md"]
    monkeypatch.setenv(FLAG, "true")
    on = run()
    assert on["report"].final_status == "pass" and on["report"].attempts == 1
    assert SUMMARY in save.call_args.args[1]["output_json"].obj["signal"]
    assert SUMMARY in on["output_md"] and "추정치 대비(%)" in on["output_md"]
    sample.write_text(sample.read_text(encoding="utf-8").replace("2026-10-21", "2026-10-29"), encoding="utf-8")
    assert run()["output_md"] == off["output_md"]
    assert llm.generate.call_args_list == [llm.generate.call_args] * 3
