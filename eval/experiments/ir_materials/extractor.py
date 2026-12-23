"""Extract divisional results, verbatim current-quarter causal statements, and outlook from IR files.

Never accesses the database or external network; operates strictly on local gitignored files
listed in manifest.csv.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal

from eval.experiments.ir_materials.pdf_text import PageText, extract_pdf_pages

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]

Usability = Literal["사용 가능", "사용 불가", "사용 불가(공개일 미확인)", "없음", "holdout"]

_DISCLAIMER_RE = re.compile(
    r"유의사항|Disclaimer|외부감사인의\s*(?:회계)?(?:감사|검토)|예측정보|자본시장과\s*금융투자업"
)
_OUTLOOK_HEADING_RE = re.compile(
    r"^(?:전망|시장\s*전망|당사\s*계획|['‘’]?\d{2}\s*\.?\s*\d분기\s*전망|['‘’]?\d{2}\s*년\s*(?:전망|하반기)|"
    r"20\d{2}\s*년\s*(?:\d분기|하반기|상반기)?\s*(?:전망)?)$"
)
_OUTLOOK_TEXT_RE = re.compile(
    r"전망|예상|예정|계획|방침|기대|추진|목표|내다봤|이어질\s*것|확대할\s*것|강화하겠|지속될\s*것|"
    r"나설\s*계획|키워간다는|가속화할|공급할\s*예정|준비\s*중|검토\s*중"
)
_CAUSE_RE = re.compile(
    r"기여|견인|영향|힘입|따른|따라|인해|인한|때문|바탕으로|속에서|가운데|주도|호조|부진|감소로|증가로|"
    r"확대로|상승으로|하락으로|절감으로|효율화로|효과로|부담으로|대응하여|대응으로|비경상\s*요인|"
    r"가격\s*상승|판매\s*확대|수요\s*강세|원가\s*(?:상승|개선|부담)|환율\s*(?:상승|하락)"
)
# draft_v3.1 원인 분류 보정(docs/draft_v3_1_rules.md 2장). 회사·문항 전용 단어 없이 일반 규칙만 쓴다.
# 1) 끝이 금액·비율로 끝나는 줄은 서술어 없는 "계정 + 금액" 줄이라 원인이 아니다.
_ENDS_WITH_AMOUNT_RE = re.compile(r"[-+]?\d[\d.,]*\s*(?:조\s*원?|억\s*원?|원|%p?|배|bp)?\s*[)\]]?\s*$")
# 2) 재무상태·주주환원 변화가 결과인 문장은 원인이 아니다(같은 문장에 손익 변동이 함께 있으면 예외).
_BALANCE_RESULT_RE = re.compile(
    r"현금성\s*자산|순현금|차입금|현금\s*흐름|배당|자사주|주주\s*환원|부채\s*비율|재무\s*구조"
)
_PL_CHANGE_RE = re.compile(
    r"(?:매출|영업이익|순이익|수익성)[^.]{0,30}?(?:증가|감소|확대|축소|개선|악화|상승|하락|성장|늘|줄|흑자|적자)"
)
# 3) 지시어로 시작하는 문장은 그 문장 안에 실적 결과와 원인 표지가 함께 있어야 원인이다.
_DEMONSTRATIVE_RE = re.compile(
    r"^(?:이에\s*따라|이\s*같은|이와\s*같은|이러한|이를\s*통해|이로\s*인해|이처럼|그\s*결과)\s*"
)
# 4) 회사의 견해를 전하는 분석·진단·판단·평가 문장은 원인이 아니다(손익 지표 바로 뒤에 증감이 붙으면 예외).
_ANALYSIS_RE = re.compile(r"(?:분석|진단|판단|평가)했다")
_PL_CHANGE_NEAR_RE = re.compile(
    r"(?:매출|영업이익|순이익|수익성)[^.]{0,10}?(?:증가|감소|확대|축소|개선|악화|상승|하락|성장|늘|줄|흑자|적자)"
)
_PERF_RE = re.compile(r"매출|영업이익|순이익|이익|수익성|실적|손익")
# draft_v3.2(docs/draft_v3_2_rules.md 3장) 5) 분기 원인 후보에서 연간 범위를 명시한 문장은 뺀다.
_ANNUAL_RANGE_RE = re.compile(r"연간\s*(?:기준|최대|매출|영업이익)|상반기.*하반기")
# draft_v3.2 전망 페이지 보강: 상단 6줄의 계획·전략 표지, 서술 줄 중 전망 줄 비율 하한
_OUTLOOK_HEAD_V32_RE = re.compile(r"계획\s*유지|성장\s*계획|전략")
OUTLOOK_LINE_RATIO = 0.5
NARRATIVE_MIN_CHARS = 12  # 원인·전망 항목의 최소 길이와 같다
_CHANGE_RE = re.compile(r"증가|감소|확대|축소|개선|악화|상승|하락|성장|늘|줄|흑자|적자|경신|달성|호조|부진")


def is_cause_statement(text: str) -> bool:
    """_CAUSE_RE로 걸린 줄·문장이 실적 변동의 원인 서술인지(전망 판별은 호출 전에 한다)."""
    line = text.strip()
    if _ANNUAL_RANGE_RE.search(line):
        return False
    if _ENDS_WITH_AMOUNT_RE.search(line):
        return False
    if _BALANCE_RESULT_RE.search(line) and not _PL_CHANGE_RE.search(line):
        return False
    if _ANALYSIS_RE.search(line) and not _PL_CHANGE_NEAR_RE.search(line):
        return False
    if m := _DEMONSTRATIVE_RE.match(line):
        rest = line[m.end():]
        return bool(_PERF_RE.search(rest) and _CHANGE_RE.search(rest) and _CAUSE_RE.search(rest))
    return True


_SEGMENT_PAGE_RE = re.compile(
    r"사업\s*부문별\s*(?:매출|실적)|매출\s*분석|이익\s*분석|경영실적\s*비교표|경영실적\s*요약"
)
_SEGMENT_LINE_RE = re.compile(
    r"^(?:총액|DX\s*부문|MX\s*/\s*네트워크|MX|VD\s*/\s*DA|VD|DS(?:\s*부문)?|메모리|SDC|Harman|"
    r"DRAM|NAND|매출액?|영업이익|영업이익률|당기순이익|EBITDA|B/G|ASP|영업외손익)\b"
)
_SKIP_LINE_RE = re.compile(
    r"^(?:※\s*배경사진|※\s*사진|※\s*본\s*자료|※\s*각\s*사업군|\*\s*(?:DS:|DX:|Harman|VD/DA|현금|차입금|EBITDA|D&A)|"
    r"감사합니다|T\s*H\s*E\s*E\s*N\s*D|목차|발표자\s*소개|별첨\s*[1-4]|\[첨부\d\]|~~|\d{1,2})$"
)
_PUB_TIME_RE = re.compile(r'property="article:published_time"\s+content="(\d{4}-\d{2}-\d{2})')
_BULLET_RE = re.compile(r"^[•·▪➢\-]\s*")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class ManifestRow:
    company: str
    stock_code: str
    quarter: str
    doc_type: str
    title: str
    published_date: str
    date_source: str
    eval_question_id: str
    eval_as_of: str
    usability: str
    collection_status: str
    local_file: str
    source_url: str


@dataclass(frozen=True)
class ExtractedItem:
    page: int
    section: str
    text: str
    page_title: str = ""  # draft_v3.2: IR발표자료 슬라이드 첫 줄(원문 그대로). 보도자료는 빈 값


@dataclass(frozen=True)
class DocumentSummary:
    segment_results: list[ExtractedItem]
    change_reasons: list[ExtractedItem]
    outlook: list[ExtractedItem]


def evaluate_usability(published_date: str, as_of: str) -> Usability:
    """Block materials published after eval_as_of or with unconfirmed dates."""
    pub_s = published_date.strip() if published_date else ""
    as_of_s = as_of.strip() if as_of else ""
    if pub_s == "없음":
        return "없음"
    if not pub_s or pub_s == "미확인":
        return "사용 불가(공개일 미확인)"
    if not as_of_s:
        return "holdout"
    pub = date.fromisoformat(pub_s)
    cutoff = date.fromisoformat(as_of_s)
    return "사용 가능" if pub <= cutoff else "사용 불가"


def load_eval_cutoffs(
    eval_set_path: Path = REPO_ROOT / "data" / "gold" / "eval_set.jsonl",
) -> dict[tuple[str, str], tuple[str, str]]:
    """Map (stock_code, quarter_label e.g. '4Q25') -> (question_id, as_of)."""
    cutoffs: dict[tuple[str, str], tuple[str, str]] = {}
    for line in eval_set_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        q_label = f"{row['q']}Q{row['fy'] % 100:02d}"
        cutoffs[(row["stock_code"], q_label)] = (row["id"], row["as_of"])
    return cutoffs


def load_manifest(manifest_path: Path = HERE / "manifest.csv") -> list[ManifestRow]:
    with manifest_path.open(encoding="utf-8-sig", newline="") as f:
        return [ManifestRow(**row) for row in csv.DictReader(f)]


class _ArticleHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_article = False
        self.depth = 0
        self.skip = 0
        self.buf: list[str] = []
        self.lines: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        d = dict(attrs)
        cls = d.get("class") or ""
        if not self.in_article and tag in ("div", "article") and (
            "entry-content" in cls or "post-content" in cls or "view_con" in cls
        ):
            self.in_article = True
            self.depth = 1
            return
        if self.in_article:
            self.depth += 1
            if tag in ("script", "style", "noscript"):
                self.skip += 1
            elif tag in ("p", "li", "tr", "h1", "h2", "h3", "h4", "br"):
                self._flush()

    def handle_endtag(self, tag: str) -> None:
        if not self.in_article:
            return
        if tag in ("script", "style", "noscript") and self.skip:
            self.skip -= 1
        elif tag in ("p", "li", "tr", "h1", "h2", "h3", "h4", "div"):
            self._flush()
        elif tag in ("td", "th"):
            self.buf.append(" | ")
        self.depth -= 1
        if self.depth <= 0:
            self.in_article = False

    def handle_data(self, data: str) -> None:
        if self.in_article and not self.skip:
            self.buf.append(data)

    def _flush(self) -> None:
        s = " ".join("".join(self.buf).split()).strip(" |")
        if s:
            self.lines.append(s)
        self.buf.clear()


def extract_html_press_release(html_text: str) -> tuple[str, list[PageText]]:
    """Extract publication date (or '미확인') and body text (as page 1) from press-release HTML."""
    m = _PUB_TIME_RE.search(html_text)
    pub_date = m.group(1) if m else "미확인"
    parser = _ArticleHTMLParser()
    parser.feed(html_text)
    parser._flush()
    return pub_date, [PageText(page=1, text="\n".join(parser.lines))]


def _merge_wrapped_bullets(lines: list[str]) -> list[str]:
    """Rejoin multi-line PDF bullets while preserving headings and table rows."""
    merged: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line or _SKIP_LINE_RE.match(line):
            continue
        is_new = (
            bool(_BULLET_RE.match(line))
            or bool(_OUTLOOK_HEADING_RE.match(line))
            or line.startswith(("■", "※", "✓", "①", "②", "③", "", "➔"))
            or len(line) <= 18
            or bool(re.match(r"^(?:S\.LSI|Foundry|MX|NW|VD|DA|Harman|중소형|대\s*형|메모리|DRAM|NAND)\b", line))
        )
        if (
            merged
            and not is_new
            and _BULLET_RE.match(merged[-1])
            and not merged[-1].endswith((".", "다", "음", "임", "됨", "함"))
            and not re.fullmatch(r"[\d.,%+\-()↑↓\s조원억]+", line)
        ):
            merged[-1] = f"{merged[-1]} {line}"
        else:
            merged.append(line)
    return merged


def _is_disclaimer_page(text: str) -> bool:
    return bool(_DISCLAIMER_RE.search(text[:300]))


def _is_outlook_page(first_lines: list[str]) -> bool:
    head = " ".join(first_lines[:6])
    return bool(
        re.search(
            r"시장\s*전망|당사\s*계획|추가\s*주주환원|Financial\s*Strategy|Product\s*/\s*Tech|"
            r"LTA|CapEx|\d\s*분기\s*B/G|실행\s*역량\s*강화|공급할\s*수\s*있는\s*역량|포트폴리오\s*강화\s*예정",
            head,
        )
    )


def _is_narrative(line: str) -> bool:
    """서술 줄: 최소 길이 이상이고 숫자·기호만으로 된 표 줄이 아니며 한글이 있는 줄."""
    return (
        len(line) >= NARRATIVE_MIN_CHARS
        and not re.fullmatch(r"[\d.,%+\-()↑↓\s조원억]+", line)
        and bool(re.search(r"[가-힣]", line))
    )


def _is_outlook_heading(line: str) -> bool:
    compact = "".join(line.split())
    return bool(_OUTLOOK_HEADING_RE.match(line) or re.match(r"^['‘’]?\d{2}\.?\s*\d?분기?전망", compact))


def _is_outlook_page_v32(raw_lines: list[str], lines: list[str]) -> bool:
    """draft_v3.2: 상단 6줄에 계획·전략 표지가 있거나, 서술 줄의 절반 이상이 전망 표현이면 페이지 전체가 전망이다.

    서술 줄은 첫 전망 제목(예: "전망") 앞의 줄만 센다. 제목 아래 줄은 이미 제목으로 전망이 되므로 비율에 넣지 않는다.
    """
    if _OUTLOOK_HEAD_V32_RE.search(" ".join(raw_lines[:6])):
        return True
    before = []
    for ln in lines:
        if _is_outlook_heading(ln):
            break
        before.append(ln)
    narrative = [ln for ln in before if _is_narrative(ln) and not _DISCLAIMER_RE.search(ln)]
    outlook = [ln for ln in narrative if _OUTLOOK_TEXT_RE.search(ln)]
    return bool(narrative) and len(outlook) >= OUTLOOK_LINE_RATIO * len(narrative)


def extract_ir_summary(pages: list[PageText], doc_type: str) -> DocumentSummary:
    """Classify extracted pages into segment results, current-quarter causal statements, and outlook."""
    segment_results: list[ExtractedItem] = []
    change_reasons: list[ExtractedItem] = []
    outlook: list[ExtractedItem] = []

    for pg in pages:
        raw_lines = [ln.strip() for ln in pg.text.splitlines() if ln.strip()]
        if not raw_lines:
            continue
        if doc_type == "IR발표자료" and (pg.page <= 2 or _is_disclaimer_page(pg.text)):
            continue

        section = raw_lines[0][:60]
        if doc_type == "보도자료":
            _classify_press_release(pg.page, raw_lines, segment_results, change_reasons, outlook)
            continue

        # IR Presentation PDF
        head3 = " ".join(raw_lines[:3])
        if re.search(r"요약재무상태|요약현금흐름|현금흐름표|\[첨부[12]\]|재무\s*상태", head3):
            continue

        is_seg_page = bool(_SEGMENT_PAGE_RE.search(" ".join(raw_lines[:4])))
        lines = _merge_wrapped_bullets(raw_lines)
        in_outlook = _is_outlook_page(raw_lines) or _is_outlook_page_v32(raw_lines, lines)
        sub_section = section
        title = raw_lines[0]

        for line in lines:
            if _DISCLAIMER_RE.search(line):
                continue
            if _is_outlook_heading(line):
                in_outlook = True
                continue
            if re.match(r"^(?:S\.LSI|Foundry|MX|NW|VD|DA|Harman|중소형|대\s*형|메모리|DRAM|NAND|DS|DX|SDC)$", line):
                sub_section = f"{section} / {line}"
                continue
            if is_seg_page and _SEGMENT_LINE_RE.match(line) and re.search(r"\d", line):
                segment_results.append(ExtractedItem(pg.page, sub_section, line, title))
                continue
            if in_outlook or _OUTLOOK_TEXT_RE.search(line):
                if len(line) >= 12 and not re.fullmatch(r"[\d.,%+\-()↑↓\s조원억]+", line):
                    outlook.append(ExtractedItem(pg.page, sub_section, line, title))
                continue
            if _CAUSE_RE.search(line) and len(line) >= 12 and is_cause_statement(line):
                change_reasons.append(ExtractedItem(pg.page, sub_section, line, title))

    return DocumentSummary(
        segment_results=segment_results,
        change_reasons=change_reasons,
        outlook=outlook,
    )


def _classify_press_release(
    page: int,
    lines: list[str],
    segment_results: list[ExtractedItem],
    change_reasons: list[ExtractedItem],
    outlook: list[ExtractedItem],
) -> None:
    in_table = False
    for line in lines:
        if _DISCLAIMER_RE.search(line):
            break
        if "경영실적 비교표" in line:
            in_table = True
            segment_results.append(ExtractedItem(page=page, section="실적 비교표", text=line))
            continue
        if in_table:
            if line.startswith("※"):
                in_table = False
            else:
                segment_results.append(ExtractedItem(page=page, section="실적 비교표", text=line))
            continue
        if line.startswith("*"):
            continue
        for sent in _SENT_SPLIT_RE.split(line):
            s = sent.strip()
            if len(s) < 15:
                continue
            if _OUTLOOK_TEXT_RE.search(s):
                outlook.append(ExtractedItem(page=page, section="보도자료 전망", text=s))
            elif _CAUSE_RE.search(s) and is_cause_statement(s):
                change_reasons.append(ExtractedItem(page=page, section="보도자료 원인", text=s))


def extract_row(row: ManifestRow, repo_root: Path = REPO_ROOT) -> DocumentSummary | None:
    """Extract summary for one manifest row if its raw file exists locally."""
    if not row.local_file:
        return None
    path = repo_root / row.local_file
    if not path.exists():
        return None
    if path.suffix.lower() == ".pdf":
        pages = extract_pdf_pages(path)
    else:
        _, pages = extract_html_press_release(path.read_text(encoding="utf-8", errors="replace"))
    return extract_ir_summary(pages, row.doc_type)


def render_markdown_report(manifest_path: Path = HERE / "manifest.csv", repo_root: Path = REPO_ROOT) -> str:
    rows = load_manifest(manifest_path)
    out: list[str] = ["# IR 자료 추출 요약 (로컬 생성본 — Git 미포함)", ""]
    for row in rows:
        usability = evaluate_usability(row.published_date, row.eval_as_of)
        out.append(
            f"## {row.company} {row.quarter} — {row.doc_type} "
            f"(공개일: {row.published_date} | {row.eval_question_id} as_of: {row.eval_as_of} | **{usability}**)"
        )
        out.append(f"- 출처 URL: {row.source_url}")
        out.append(f"- 수집 상태: {row.collection_status}")
        summary = extract_row(row, repo_root=repo_root)
        if summary is None:
            out.append("- 본문 추출: 미수집(수동 다운로드 필요)")
            out.append("")
            continue
        out.append("### 사업부/실적 요약")
        for item in summary.segment_results[:20]:
            out.append(f"- [p.{item.page} | {item.section}] {item.text}")
        out.append("### 이번 분기 실적이 변한 이유 (원문)")
        for item in summary.change_reasons:
            out.append(f"- [p.{item.page} | {item.section}] {item.text}")
        out.append("### 앞으로의 전망 (분리)")
        for item in summary.outlook:
            out.append(f"- [p.{item.page} | {item.section}] {item.text}")
        out.append("")
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract structured IR summaries from local raw files.")
    parser.add_argument("--manifest", type=Path, default=HERE / "manifest.csv")
    default_out = REPO_ROOT / "data" / "raw" / "ir_materials" / "extracted_summary.md"
    parser.add_argument("--out", type=Path, default=default_out)
    args = parser.parse_args()
    report = render_markdown_report(args.manifest)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8")
    print(f"Wrote {args.out} ({len(report)} chars)")


if __name__ == "__main__":
    main()
