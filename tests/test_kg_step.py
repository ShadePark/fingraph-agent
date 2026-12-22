"""Q20 관계 오류 회귀. 기업명은 configs/entities.yaml, 관계는 승인한 SYN_001~003.md에서 읽는다."""

from datetime import date
from unittest.mock import Mock

import pytest

from fingraph.agent import nodes
from fingraph.agent.graph import run_draft
from fingraph.config import load_analysts
from fingraph.kg.normalize import AliasIndex, normalize, read_reviews
from fingraph.kg.step import render_step
from fingraph.schemas import KGEdge, KGPath, QuarterRow
from fingraph.verify.kg_relations import check_kg_relations

pytestmark = pytest.mark.unit
ROOT, MIDDLE, END = "KR:000660", "KR:005930", "KR:240810"
AS_OF = date(2026, 10, 28)
INDEX = AliasIndex.load()
A, B, C = (INDEX.resolve(cid).aliases[1] for cid in (ROOT, MIDDLE, END))
# docs/eval_io.md §8, Q20 FinGraph + Qwen, draft_id 582e2f6d-04eb-40a3-8c23-5bad7ec5e795.
BAD = f"{A}는 {B}와 HBM 공급 계약을 두고 경쟁하며, {C}와는 박막 증착 장비 공급 계약을 맺고 있다."
TAG = f"[근거 경로: {A} —경쟁— {B} ←공급— {C} · 가상]"


@pytest.fixture
def edges():
    approved, _ = normalize(read_reviews(), INDEX)
    return {
        r.item.review_id: KGEdge(
            source=r.source.canonical_id,
            target=r.target.canonical_id,
            relation=r.item.relation,
            source_doc=r.item.source_doc,
            source_date=r.item.source_date,
            evidence=r.item.evidence,
            is_synthetic=r.item.is_synthetic,
        )
        for r in approved
    }


@pytest.fixture
def path(edges):
    return KGPath(edges=(edges["SYN_001-02"], edges["SYN_002-01"]))


def test_q20_actual_step_is_flagged_before_rewriting(path):
    (error,) = check_kg_relations(BAD, ROOT, [path])
    assert (error.field, error.rule) == ("step", "source")
    assert "직접" in error.detail and BAD not in error.text


@pytest.mark.parametrize(
    "text",
    [
        f"{C}가 {A}에 장비를 공급한다.",
        f"{A}는 {C}와 계약을 체결했다.",
        f"{END} → {ROOT} 공급",
        f"{INDEX.resolve(ROOT).aliases[-1].upper()}에 240810이 장비를 납품한다.",
    ],
)
def test_direct_trade_either_order_and_aliases(path, text):
    assert check_kg_relations(text, ROOT, [path])


@pytest.mark.parametrize(
    "text",
    [
        f"{A}는 {B}와 HBM 공급 계약을 두고 경쟁한다. {C}는 {B}에 장비를 공급한다.",
        f"{A}는 {B}와 경쟁하며, {C}는 {B}에 공급한다.",
        f"{C}는 {A}의 경쟁사인 {B}에 장비를 공급한다.",
        f"{A}와 {C}는 공급 계약을 두고 경쟁한다.",
        f"{A}와 {C}의 수주 흐름 확인 필요.",
        f"{A}와 {C} 사이의 직접 거래 근거가 없다.",
        f"{A}와 {C}의 수요 변화 확인 필요.",
        "HBM 생산 일정 확인 필요.",
    ],
)
def test_no_false_alarm_on_supported_edges_or_interpretation(path, text):
    assert not check_kg_relations(text, ROOT, [path])


def test_q20_fact_direction_tag_and_no_model_claim(path):
    step = render_step(BAD, ROOT, [path])
    assert f"{C} 측이 {B} 측에 공급한다." in step
    assert "계약" not in step and "확인 필요" in step
    assert step.splitlines()[-1] == TAG
    assert not check_kg_relations(step, ROOT, [path])


def test_reverse_traversal_and_mixed_synthetic_path(path):
    first, second = path.edges
    reversed_path = KGPath(edges=(second.model_copy(update={"is_synthetic": False}), first))
    step = render_step("수주 흐름 확인 필요.", END, [reversed_path])
    assert f"[근거 경로: {C} —공급→ {B} —경쟁— {A} · 가상]" in step
    assert f"{C} 측이 {B} 측에 공급한다." in step
    assert "수주 흐름 확인 필요." in step


def test_multiple_paths_shared_fact_once_and_no_invented_tags(path, edges):
    other = KGPath(edges=(path.edges[0], edges["SYN_003-01"]))
    step = render_step("[근거 경로: 조작] 확인 필요.", ROOT, [path, other])
    assert step.count("[근거 경로:") == 2 and step.count("경쟁한다.") == 1
    assert "조작" not in step and TAG in step
    assert render_step(BAD, ROOT, []) == "추가 확인 필요."


def test_real_path_has_no_synthetic_label_and_ignores_free_text(path):
    real = KGPath(edges=tuple(edge.model_copy(update={"is_synthetic": False, "evidence": BAD}) for edge in path.edges))
    step = render_step(BAD + " 확인 필요.", ROOT, [real])
    assert "가상" not in step and "계약" not in step
    assert step.endswith(TAG.replace(" · 가상", ""))


@pytest.mark.parametrize("corrected", [False, True])
def test_graph_checks_model_before_render_and_saves_full_evidence(path, monkeypatch, corrected):
    # 공시 20261028800036, Q20. 금액은 이번 관계 검증에서 사용하지 않는다.
    row = QuarterRow(
        fiscal_year=2026,
        quarter=3,
        available_at=AS_OF,
        status="P",
        basis="CFS",
        rcept_no="20261028800036",
        revenue=None,
        op_income=None,
        net_income_ctl=None,
    )
    monkeypatch.setattr(nodes, "get_company", Mock(return_value=("00164779", A)))
    monkeypatch.setattr(nodes, "get_quarterly", Mock(return_value=[row]))
    monkeypatch.setattr(nodes, "get_disclosures", Mock(return_value={row.rcept_no: ("공시", AS_OF)}))
    save = Mock(return_value="mock")
    monkeypatch.setattr(nodes, "insert_draft", save)
    llm = Mock()
    raw = {"signal": "실적 발표.", "key": [], "step": BAD, "context": []}
    bad = Mock(parsed_json=raw, model_id="mock")
    good = Mock(parsed_json={**raw, "step": "수주 흐름 확인 필요."}, model_id="mock")
    llm.generate.side_effect = [bad, good] if corrected else [bad] * 3
    conn = Mock()
    conn.execute.side_effect = lambda sql, params: Mock(fetchall=lambda: []) if "name FROM" in sql else []
    deps = nodes.Deps(
        conn, llm, load_analysts(), Mock(return_value=[]), Mock(return_value=[path]), estimates_enabled=False
    )
    state = run_draft(deps, "memory", "000660", 2026, 3, AS_OF)
    report = state["report"]
    if corrected:
        assert (report.final_status, report.attempts, report.corrected) == ("pass", 2, 1)
        assert "수주 흐름 확인 필요." in state["output"].step
    else:
        assert (report.final_status, report.attempts, report.detected) == ("warning", 3, 3)
        assert "추가 확인 필요." in state["output"].step
    assert "직접 공급" in llm.generate.call_args.args[1] and BAD not in llm.generate.call_args.args[1]
    assert "확인 필요" in llm.generate.call_args.args[0]
    record = save.call_args.args[1]
    assert record["prompt_version"] == "draft_v2"
    assert record["retrieval"].obj["kg_evidence"] == [path.model_dump(mode="json")]
    assert record["output_json"].obj["step"] == state["output"].step
    assert state["output"].signal == raw["signal"]
    for text in (state["output"].step, state["output_md"], record["output_md"]):
        assert "계약을 맺고 있다" not in text and TAG in text
        assert text.count(TAG) == 1
    assert (
        record["output_md"].index("**Step:**") < record["output_md"].index(TAG) < record["output_md"].index("### 분기")
    )


def test_draft_v1_keeps_model_step_and_skips_kg_relation_check_for_eval_reproduction(path, monkeypatch):
    # 기존 평가(draft_v1) 재현: v1은 Step 조립·관계 검증 전과 같은 출력·재생성 횟수를 낸다. 공시 20261028800036, Q20.
    row = QuarterRow(
        fiscal_year=2026, quarter=3, available_at=AS_OF, status="P", basis="CFS", rcept_no="20261028800036",
        revenue=None, op_income=None, net_income_ctl=None,
    )  # fmt: skip
    monkeypatch.setattr(nodes, "get_company", Mock(return_value=("00164779", A)))
    monkeypatch.setattr(nodes, "get_quarterly", Mock(return_value=[row]))
    monkeypatch.setattr(nodes, "get_disclosures", Mock(return_value={row.rcept_no: ("공시", AS_OF)}))
    save = Mock(return_value="mock")
    monkeypatch.setattr(nodes, "insert_draft", save)
    raw = {"signal": "실적 발표.", "key": "공시 참고.", "key_source_ids": [row.rcept_no], "step": BAD, "context": []}
    llm = Mock()
    llm.generate.return_value = Mock(parsed_json=raw, model_id="mock")
    conn = Mock()
    conn.execute.side_effect = lambda sql, params: Mock(fetchall=lambda: []) if "name FROM" in sql else []
    deps = nodes.Deps(
        conn, llm, load_analysts(), Mock(return_value=[]), Mock(return_value=[path]),
        prompt_version="draft_v1", estimates_enabled=False,
    )  # fmt: skip
    state = run_draft(deps, "memory", "000660", 2026, 3, AS_OF)
    assert (state["report"].final_status, state["report"].attempts) == ("pass", 1)
    assert state["output"].step == BAD
    assert TAG not in state["output_md"]
    assert save.call_args.args[1]["prompt_version"] == "draft_v1"
