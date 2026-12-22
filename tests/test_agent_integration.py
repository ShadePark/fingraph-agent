"""FinGraph 파이프라인 (SPEC 6.2): 재생성 최대 2회, Verifier 리포트, drafts 저장, as_of 차단.

LLM과 검색 함수는 가짜로 바꾸고, 실적 행은 corp 00164779 실제 공시(3Q25 F 20251114001805,
2Q26 F 20260814003509, 3Q26P 20261028800036)로 넣는다. fingraph_test DB에서만 돈다.
"""

import json
from datetime import date
from pathlib import Path

import pytest

from eval.baseline import run_baseline
from fingraph.agent.graph import run_draft
from fingraph.agent.nodes import Deps
from fingraph.config import load_analysts
from fingraph.db.repo import upsert_company, upsert_disclosure, upsert_financial
from fingraph.ingest.financials import parse_report
from fingraph.ingest.prelim_parser import parse_prelim
from fingraph.llm.llm_client import LLMResult
from fingraph.schemas import KGEdge, KGPath, QuarterRow, RetrievedChunk

pytestmark = pytest.mark.integration

FIX = Path(__file__).parent / "fixtures"
CORP, STOCK = "00164779", "000660"
MEMO = RetrievedChunk(
    chunk_id=1, doc_id="SYN_memo_test.md", source_type="memo", doc_name="테스트 메모", doc_date=date(2026, 10, 20),
    corp_code=CORP, text="HBM 수요가 실적을 이끌었다.", is_synthetic=True,
)  # fmt: skip
GOOD = {
    "signal": "3Q26P 영업이익은 83,334십억원으로 QoQ 37.6% 늘었고 영업이익률은 79.7%다.",
    "key": "HBM 수요가 실적을 이끌었다.",
    "key_source_ids": ["SYN_memo_test.md"],
    "step": "고객사 HBM 수요 흐름을 점검한다.",
    "context": [{"text": "HBM 수요 흐름이 이어졌다.", "source_ids": ["SYN_memo_test.md"]}],
}
BANNED = {**GOOD, "step": "목표주가를 점검한다."}


class FakeLLM:
    def __init__(self, outputs: list[dict]) -> None:
        self.outputs, self.users = outputs, []

    def generate(self, system, user, json_schema, temperature=0.0, max_tokens=1500) -> LLMResult:
        self.users.append(user)
        payload = self.outputs[min(len(self.users), len(self.outputs)) - 1]
        return LLMResult(json.dumps(payload, ensure_ascii=False), payload, "fake-model", 1, 10, 10)


def f_row(name: str, quarter: int, filed: date) -> QuarterRow:
    rep = parse_report(json.loads((FIX / "fnltt" / f"{name}.json").read_text(encoding="utf-8")), "CFS")
    m = rep.three_month
    return QuarterRow(fiscal_year=rep.fiscal_year, quarter=quarter, status="F", basis="CFS", available_at=filed,
                      revenue=m.revenue, op_income=m.op_income, net_income_ctl=m.net_income_ctl,
                      rcept_no=rep.rcept_no)  # fmt: skip


@pytest.fixture
def db(db_conn):
    db_conn.execute("TRUNCATE companies, disclosures, financials, drafts CASCADE")
    p = parse_prelim((FIX / "prelim" / "20261028800036.html").read_text(encoding="utf-8"))
    rows = [
        f_row("00164779_2025_11014_CFS", 3, date(2025, 11, 14)),
        f_row("00164779_2026_11012_CFS", 2, date(2026, 8, 14)),
        QuarterRow(
            fiscal_year=2026,
            quarter=3,
            status="P",
            basis="CFS",
            available_at=date(2026, 10, 28),
            revenue=p.revenue,
            op_income=p.op_income,
            net_income_ctl=p.net_income_ctl,
            rcept_no="20261028800036",
        ),  # fmt: skip
    ]
    upsert_company(db_conn, CORP, STOCK, f"corp {CORP}")
    for r in rows:
        upsert_disclosure(
            db_conn, r.rcept_no, CORP, "test", r.available_at, "prelim" if r.status == "P" else "quarterly"
        )
        upsert_financial(db_conn, CORP, r)
    return db_conn


def deps(conn, llm, chunks=(MEMO,), paths=()) -> Deps:
    return Deps(
        conn=conn, llm=llm, analysts=load_analysts(),
        prompt_version="draft_v1",  # GOOD은 평가 당시의 문서 ID 기반 응답이다.
        retrieve_chunks=lambda query, corp_codes, as_of, k: list(chunks),
        retrieve_kg=lambda canonical_id, as_of, limit: list(paths),
    )  # fmt: skip


def test_passes_first_time_and_saves_draft_with_default_as_of(db):
    state = run_draft(deps(db, FakeLLM([GOOD])), "memory", STOCK, 2026, 3)

    assert state["as_of"] == date(2026, 10, 28)  # 잠정실적 공시일 (SPEC 4.6)
    assert state["report"].model_dump() == {"detected": 0, "corrected": 0, "attempts": 1, "final_status": "pass",
                                            "errors": [], "attempt_errors": []}  # fmt: skip
    saved = db.execute("SELECT output_md, verifier_report, attempts FROM drafts WHERE draft_id = %s",
                       (state["draft_id"],)).fetchone()  # fmt: skip
    assert "# corp 00164779 (000660) 3Q26P 실적 코멘트 초안" in saved[0]
    assert "| 영업이익 | 11,383 | 60,543 | 83,334 | 37.6% | 632.1% |" in saved[0]
    assert saved[1]["final_status"] == "pass" and saved[2] == 1


def test_regenerates_with_error_list_and_counts_correction(db):
    llm = FakeLLM([BANNED, GOOD])

    state = run_draft(deps(db, llm), "memory", STOCK, 2026, 3)

    assert (state["report"].detected, state["report"].corrected, state["report"].attempts) == (1, 1, 2)
    assert state["report"].final_status == "pass"
    assert "[이전 시도 오류]" in llm.users[1] and "목표주가" in llm.users[1]


def test_stops_after_two_regenerations_with_warning(db):
    llm = FakeLLM([BANNED])

    state = run_draft(deps(db, llm), "memory", STOCK, 2026, 3)

    assert len(llm.users) == 3
    assert (state["report"].attempts, state["report"].final_status, state["report"].detected) == (3, "warning", 3)
    assert "> Verifier 경고: 재생성 2회 후에도 남은 오류 1건" in state["output_md"]


def test_stops_when_retriever_returns_chunk_after_as_of(db):
    late = MEMO.model_copy(update={"chunk_id": 2, "doc_id": "SYN_late.md", "doc_date": date(2026, 11, 20)})

    with pytest.raises(ValueError, match="이후 청크"):
        run_draft(deps(db, FakeLLM([GOOD]), chunks=(MEMO, late)), "memory", STOCK, 2026, 3)


def test_stops_when_quarter_not_yet_published_at_as_of(db):
    with pytest.raises(ValueError, match="공개되지 않음"):
        run_draft(deps(db, FakeLLM([GOOD])), "memory", STOCK, 2026, 3, as_of=date(2026, 10, 27))


def edge(source: str, target: str) -> KGEdge:
    return KGEdge(source=source, relation="SUPPLIES_TO", target=target, source_doc="SYN_memo_test.md",
                  source_date=date(2026, 10, 20), evidence="테스트 관계", is_synthetic=True)  # fmt: skip


def test_key_may_cite_the_quarter_filing_and_retrieval_is_saved(db):
    cites_filing = {**GOOD, "key_source_ids": ["20261028800036"]}  # 실적표 출처 공시(잠정)
    long_memo = MEMO.model_copy(update={"text": "가" * 2000})
    path = KGPath(edges=(edge("KR:000660", "EXT:CUSTOMER_A"), edge("EXT:CUSTOMER_A", "EXT:CUSTOMER_B")))

    state = run_draft(deps(db, FakeLLM([cites_filing]), chunks=(long_memo,), paths=(path,)), "memory", STOCK, 2026, 3)

    assert state["report"].final_status == "pass"
    assert len(state["chunks"][0].text) == 600  # 프롬프트·Verifier가 같은 잘린 텍스트를 본다
    saved = db.execute("SELECT retrieval FROM drafts WHERE draft_id = %s", (state["draft_id"],)).fetchone()[0]
    assert saved["chunks"] == [{"chunk_id": 1, "doc_id": "SYN_memo_test.md", "source_type": "memo",
                                "doc_name": "테스트 메모", "doc_date": "2026-10-20", "corp_code": CORP,
                                "is_synthetic": True}]  # fmt: skip
    assert saved["kg_paths"] == [["KR:000660", "SUPPLIES_TO", "EXT:CUSTOMER_A",
                                  "EXT:CUSTOMER_A", "SUPPLIES_TO", "EXT:CUSTOMER_B", True]]  # fmt: skip
    assert saved["kg_evidence"][0]["edges"][0] == {
        "source": "KR:000660", "relation": "SUPPLIES_TO", "target": "EXT:CUSTOMER_A",
        "source_doc": "SYN_memo_test.md", "source_date": "2026-10-20", "evidence": "테스트 관계", "is_synthetic": True,
    }  # fmt: skip
    assert "20261028800036" in saved["filings"]


def test_stops_when_kg_path_does_not_start_at_company(db):
    broken = KGPath(edges=(edge("EXT:CUSTOMER_A", "EXT:CUSTOMER_B"), edge("EXT:CUSTOMER_B", "EXT:CUSTOMER_C")))

    with pytest.raises(ValueError, match="시작하지 않음"):
        run_draft(deps(db, FakeLLM([GOOD]), paths=(broken,)), "memory", STOCK, 2026, 3)


def test_schema_invalid_output_is_retried_once(db):
    llm = FakeLLM([{"signal": "context 빠짐"}, GOOD])

    state = run_draft(deps(db, llm), "memory", STOCK, 2026, 3)

    assert len(llm.users) == 2 and state["report"].attempts == 1


# --- Baseline (SPEC 9.2): 같은 청크·같은 양식, SQL 값·KG·Verifier 없음
class FakeTextLLM:
    def __init__(self, text: str) -> None:
        self.text, self.users, self.schemas = text, [], []

    def generate(self, system, user, json_schema, temperature=0.0, max_tokens=1500) -> LLMResult:
        self.users.append(user)
        self.schemas.append(json_schema)
        return LLMResult(self.text, None, "fake-model", 1, 10, 10)


def test_baseline_gets_only_chunks_and_saves_markdown_without_verifier(db):
    md = json.loads((FIX / "mock_response.json").read_text(encoding="utf-8"))[0]["output_md"]
    llm = FakeTextLLM(f"```markdown\n{md}\n```")

    result = run_baseline(deps(db, llm), "memory", STOCK, 2026, 3, date(2026, 10, 28))

    assert llm.schemas == [None]
    assert "| 구분 | 3Q25 | 2Q26 | 3Q26P | QoQ | YoY |" in llm.users[0]
    assert "83,334" not in llm.users[0] and "SYN_memo_test.md" in llm.users[0]  # SQL 값은 주입하지 않는다
    assert result["output_md"].startswith("# SK하이닉스") and result["report"] is None
    row = db.execute("SELECT pipeline, prompt_version, verifier_report, output_json, retrieval->'kg_paths' "
                     "FROM drafts WHERE draft_id = %s", (result["draft_id"],)).fetchone()  # fmt: skip
    assert row == ("baseline", "baseline_v1", None, None, [])
