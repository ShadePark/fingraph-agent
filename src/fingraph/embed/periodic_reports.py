"""Offline DART section extraction for the isolated retrieval experiment."""

import re
import zipfile
from pathlib import Path

from fingraph.ingest.chunker import _Body, _split

SECTIONS = {"II.사업의내용": "II", "IV.이사의경영진단및분석의견": "IV"}
SECTION = re.compile(r"<SECTION-1\b[^>]*>\s*<TITLE[^>]*>([^<]*)</TITLE>(.*?)</SECTION-1>", re.S | re.I)
NOTICE = re.compile(
    r"기업공시서식|기재를?생략|기재하지|해당사항이?없|해당없음|참조하시|참고하시|참조바랍니다|"
    r"정보제공(대상|내역|일자|자)|연락처|전화번호|공시책임자|공시담당자|본문위치로이동|"
    r"전망치와|예측정보에대한주의|실제결과와|실제결과는|법적책임|외부감사인의회계감사|"
    r"투자판단에참고|결산실적공시예고|해당항목을|기재되지|홈페이지를참|공시서류작성|사업보고서에기재할예정"
)
AMOUNT = re.compile(r"\d,\d{3}|\d+\.\d+%?|\d+\s*(?:%|억원|백만원)|\|\s*[(+-]?\d+\s*(?:\||$)")
LETTERS = re.compile("[가-힣a-zA-Z]")


def useful(text: str) -> bool:
    compact = "".join(text.split())
    if not compact or NOTICE.search(compact):
        return False
    if re.search("참고하십시오|예측정보|납기일은.*변경될수있습니다", compact):
        return False
    if re.search(r"\|\s*[-–—ㆍ]+\s*(?:\|\s*[-–—ㆍ ]*)+$", text) and not AMOUNT.search(text):
        return False
    if re.fullmatch(r"[\W\d_]+", compact) or compact.startswith(("※관련공시", "단위:", "(단위:")):
        return False
    return bool(AMOUNT.search(text)) or len(LETTERS.findall(text)) >= 20


def extract(xml: str) -> list[tuple[str, str]]:
    """Only top-level II and IV, never the table of contents or audit attachments."""
    seen = set()
    parts = []
    for title, content in SECTION.findall(xml):
        section = SECTIONS.get("".join(title.split()))
        if not section:
            continue
        seen.add(section)
        parser = _Body()
        parser.feed(content)
        parser.close()
        parser.flush("p")
        rows = []
        caution = False
        for tag, value in parser.rows:
            compact = "".join(value.split())
            if tag == "title":
                caution = "예측정보" in compact and "주의" in compact
            if caution or (len(compact) < 220 and NOTICE.search(compact)):
                continue
            if tag == "tr" and not useful(value) and not re.search("단위|당기|전기|구분|기말", compact):
                continue
            rows.append((tag, value))
        for item in _split(rows):
            if any(useful(line) for line in item.splitlines()):
                parts.append((section, item))
    if seen != {"II", "IV"}:
        raise ValueError(f"Missing DART sections, found {seen}")
    return list(dict.fromkeys(parts))


def read_parts(cache: Path, receipt: str):
    if not re.fullmatch(r"\d{14}", receipt):
        raise ValueError("Invalid receipt")
    with zipfile.ZipFile(cache / f"{receipt}.zip") as archive:
        xml = archive.read(f"{receipt}.xml").decode("utf8")
    return extract(xml)


def priority(docs, gold):
    """Latest publication per question. ISO dates sort in chronological order."""
    result = {}
    for key, q in gold.items():
        candidates = [(d, rid) for rid, d, code, *_ in docs if code == q["stock_code"] and d <= q["as_of"]]
        result[key] = max(candidates)[1] if candidates else None
    return result
