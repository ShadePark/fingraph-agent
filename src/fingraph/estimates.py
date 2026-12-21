"""애널리스트의 분기 연결 추정치와 당기 공시 비교. 프롬프트에는 전달하지 않는다."""

import csv
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from fingraph.metrics import Change, compare, opm, opm_change_pp, round_half_up
from fingraph.schemas import DraftOutput, QuarterRow

ESTIMATE_DIR = Path("data/estimates")
KEYS = ("analyst_id", "stock_code", "fy", "q")
FIELDS = (*KEYS, "revenue", "op_income", "net_income_ctl", "written_at", "is_synthetic")


def estimates_enabled() -> bool:
    return os.getenv("FINGRAPH_ESTIMATES_ENABLED", "").strip().lower() == "true"


@dataclass(frozen=True)
class EstimateComparison:
    written_at: date
    is_synthetic: bool
    revenue: Change
    op_income: Change
    net_income_ctl: Change
    margin_pp: float | None

    @property
    def source(self) -> str:
        return "가상 추정치" if self.is_synthetic else "당사 추정치"

    @property
    def summary(self) -> str:
        if self.op_income.pct is None:
            return ""
        pct = round_half_up(self.op_income.pct)
        prefix = "[가상 추정치] " if self.is_synthetic else ""
        if pct == 0:
            return f"{prefix}영업이익은 당사 추정치에 부합."
        direction = "상회" if pct > 0 else "하회"
        return f"{prefix}당사 추정치 대비 영업이익 {abs(pct)}% {direction}."

    def with_summary(self, output: DraftOutput) -> DraftOutput:
        # 문장 경계를 보존해 Verifier가 기존 Signal과 별도로 검사한다.
        summary = self.summary
        if not summary:
            return output
        return output.model_copy(update={"signal": f"{output.signal}\n{summary}"})


def _won(value: str) -> int | None:
    return int(value) if value else None


def comparison_for(
    analyst_id: str,
    stock_code: str,
    actual: QuarterRow,
    as_of: date,
) -> EstimateComparison | None:
    """연결 기준만 지원한다. 기준일 필터를 먼저 적용하고 한 버전의 값만 비교한다."""
    if actual.basis != "CFS" or actual.available_at > as_of:
        return None
    key = (analyst_id, stock_code, str(actual.fiscal_year), str(actual.quarter))
    versions: dict[date, dict[str, str]] = {}
    for path in ESTIMATE_DIR.glob("*.csv"):
        with path.open(encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file)
            if reader.fieldnames != list(FIELDS):
                raise ValueError(f"{path.name} 추정치 CSV 열이 형식과 다름")
            for row in reader:
                if tuple(row[k] for k in KEYS) != key:
                    continue
                if None in row or None in row.values():
                    raise ValueError(f"{path.name} {reader.line_num}행 추정치 열 개수 오류")
                written_at = date.fromisoformat(row["written_at"])
                if written_at > as_of:
                    continue
                if written_at in versions:
                    raise ValueError(f"{written_at} 동일 분기 추정치 중복")
                if row["is_synthetic"] not in ("true", "false") or (
                    path.name.startswith("SYN_") and row["is_synthetic"] != "true"
                ):
                    raise ValueError(f"{path.name} 가상 추정치 표시 오류")
                versions[written_at] = row

    if not versions:
        return None
    latest = max(versions)
    row = versions[latest]
    revenue, op = _won(row["revenue"]), _won(row["op_income"])
    return EstimateComparison(
        written_at=latest,
        is_synthetic=row["is_synthetic"] == "true",
        revenue=compare(revenue, actual.revenue),
        op_income=compare(op, actual.op_income),
        net_income_ctl=compare(_won(row["net_income_ctl"]), actual.net_income_ctl),
        margin_pp=opm_change_pp(opm(op, revenue), opm(actual.op_income, actual.revenue)),
    )
