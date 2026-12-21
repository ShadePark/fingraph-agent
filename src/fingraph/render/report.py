"""SPEC 8장 출력 양식. 실적표는 LLM이 아니라 코드가 get_quarterly 결과(원 단위)로 그린다.

십억원 변환·반올림은 여기서 한 번만 한다(불변식 4). 증감은 metrics.compare(SPEC 4.4)로만 낸다.
"""

from dataclasses import dataclass
from datetime import date

from fingraph.estimates import EstimateComparison
from fingraph.metrics import MISSING, compare, opm, opm_change_pp, round_half_up, to_bn
from fingraph.schemas import DraftOutput, QuarterRow

ITEMS = (("매출액", "revenue"), ("영업이익", "op_income"), ("지배순이익", "net_income_ctl"))


@dataclass(frozen=True)
class SourceDoc:
    doc_id: str  # rcept_no 또는 메모 파일명
    doc_name: str
    doc_date: date
    is_synthetic: bool


def _prev(fy: int, q: int) -> tuple[int, int]:
    return (fy - 1, 4) if q == 1 else (fy, q - 1)


def quarter_label(fy: int, q: int, row: QuarterRow | None) -> str:
    return f"{q}Q{fy % 100:02d}" + ("P" if row is not None and row.status == "P" else "")


def _bn(won: int | None) -> str:
    return MISSING if won is None else f"{to_bn(won):,}"


def _pct(value: float | None) -> str:
    return MISSING if value is None else str(round_half_up(value))


def _pp(value: float | None) -> str:
    return MISSING if value is None else f"{round_half_up(value)}%p"


def _get(row: QuarterRow | None, field: str) -> int | None:
    return None if row is None else getattr(row, field)


def estimate_disclaimer(disclaimer: str, comparison: EstimateComparison) -> str:
    return disclaimer.replace("추정치·투자의견 미포함", f"{comparison.source} 포함 · 투자의견 미포함")


def add_estimate_column(table: str, comparison: EstimateComparison) -> str:
    """실적표와 모의 초안에 같은 열을 붙인다. 표시된 금액을 역산하지 않는다."""
    header, separator, *lines, source = table.splitlines()
    cells = {
        "매출액": comparison.revenue.label(),
        "영업이익": comparison.op_income.label(),
        "영업이익률 (%)": _pp(comparison.margin_pp),
        "지배순이익": comparison.net_income_ctl.label(),
    }
    rows = [f"{header} 추정치 대비(%) |", f"{separator} ---: |"]
    for line in lines:
        metric = line.split("|")[1].strip()
        rows.append(f"{line} {cells[metric]} |")
    rows.extend(["", f"{source} · {comparison.source} (작성일 {comparison.written_at})"])
    return "\n".join(rows)


def render_table(rows: list[QuarterRow], fy: int, q: int, comparison: EstimateComparison | None = None) -> str:
    """열은 시간 순서(전년동기 → 직전분기 → 당기). 비교 분기 행이 없으면 값과 증감은 "미기재"."""
    by_q = {(r.fiscal_year, r.quarter): r for r in rows}
    cur = by_q.get((fy, q))
    if cur is None:
        raise ValueError(f"{q}Q{fy % 100:02d} 당기 행이 없어 실적표를 그릴 수 없음")
    keys = [(fy - 1, q), _prev(fy, q), (fy, q)]
    yago, prev = by_q.get(keys[0]), by_q.get(keys[1])
    cols = [by_q.get(k) for k in keys]

    lines = [
        "| 구분 | " + " | ".join(quarter_label(*k, r) for k, r in zip(keys, cols, strict=True)) + " | QoQ | YoY |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, field in ITEMS[:2]:
        lines.append(_item_line(name, field, cols, prev, yago, cur))
    margins = [opm(_get(r, "op_income"), _get(r, "revenue")) for r in cols]
    lines.append(
        "| 영업이익률 (%) | " + " | ".join(_pct(m) for m in margins)
        + f" | {_pp(opm_change_pp(margins[1], margins[2]))} | {_pp(opm_change_pp(margins[0], margins[2]))} |"
    )  # fmt: skip
    lines.append(_item_line(*ITEMS[2], cols, prev, yago, cur))
    basis = ", 별도 기준" if cur.basis == "OFS" else ""
    lines.append(f"자료: 전자공시(접수번호 {cur.rcept_no}{basis})")
    table = "\n".join(lines)
    return add_estimate_column(table, comparison) if comparison else table


def _item_line(
    name: str,
    field: str,
    cols: list[QuarterRow | None],
    prev: QuarterRow | None,
    yago: QuarterRow | None,
    cur: QuarterRow,
) -> str:
    values = " | ".join(_bn(_get(r, field)) for r in cols)
    qoq = compare(_get(prev, field), _get(cur, field)).label()
    yoy = compare(_get(yago, field), _get(cur, field)).label()
    return f"| {name} | {values} | {qoq} | {yoy} |"


def _source_line(output: DraftOutput, sources: dict[str, SourceDoc]) -> str:
    ids = list(dict.fromkeys(sid for line in output.context for sid in line.source_ids))
    parts = []
    for sid in ids:
        doc = sources.get(sid)
        if doc is None:
            parts.append(sid)  # 주입되지 않은 ID는 Verifier 규칙 4가 오류로 잡는다
            continue
        mark = "가상, " if doc.is_synthetic else ""
        parts.append(f"{doc.doc_name}({mark}{doc.doc_date.isoformat()})")
    return "자료: " + (", ".join(parts) if parts else MISSING)


def render_report(
    company_name: str,
    stock_code: str,
    rows: list[QuarterRow],
    fy: int,
    q: int,
    output: DraftOutput,
    disclaimer: str,
    sources: dict[str, SourceDoc],
    warning: str | None = None,
    comparison: EstimateComparison | None = None,
) -> str:
    table = render_table(rows, fy, q, comparison)
    if comparison:
        disclaimer = estimate_disclaimer(disclaimer, comparison)
    cur = next(r for r in rows if (r.fiscal_year, r.quarter) == (fy, q))
    head = f"# {company_name} ({stock_code}) {quarter_label(fy, q, cur)} 실적 코멘트 초안\n> {disclaimer}\n"
    if warning:
        head += f"\n> Verifier 경고: {warning}\n"
    context = "\n".join(f"- {line.text}" for line in output.context)
    return (
        f"{head}\n### 핵심 요약\n- **Signal:** {output.signal}\n- **Key:** {output.key}\n- **Step:** {output.step}\n\n"
        f"### 분기 연결 실적 추이 (단위: 십억원)\n{table}\n\n"
        f"### 밸류체인 영향 및 주요 맥락\n{context}\n{_source_line(output, sources)}\n"
    )
