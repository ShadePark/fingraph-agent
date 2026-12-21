"""Phase 0: 후보 종목별 최근 4분기 잠정실적 공시 유무 표.

사용: python scripts/check_prelim.py 005930 000660 ... [--end YYYYMMDD]
- corpCode.xml로 stock_code → corp_code를 찾는다(없으면 표에 "corpCode 없음").
- list.json(pblntf_ty=I)에서 report_nm에 "(잠정)실적"이 들어간 공시만 고른다.
- 공시 월로 대상 분기를 추정한다(1~3월→전년 4Q, 4~6월→1Q, 7~9월→2Q, 10~12월→3Q).
  본문 확인이 아니라 접수월 기준 추정이므로 Phase 2에서 본문 분기로 다시 확인한다.
"""

from __future__ import annotations

import argparse
import io
import logging
import os
import sys
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import requests
from dotenv import load_dotenv

DART = "https://opendart.fss.or.kr/api"
RAW = Path("data/raw")
PRELIM_MARK = "(잠정)실적"
LOOKBACK_DAYS = 365
TIMEOUT = 60

log = logging.getLogger("check_prelim")


def api_key() -> str:
    load_dotenv()
    key = os.environ.get("DART_API_KEY", "")
    if not key:
        raise SystemExit("DART_API_KEY가 .env에 없습니다.")
    return key


def corp_codes(key: str) -> dict[str, tuple[str, str]]:
    """stock_code → (corp_code, corp_name). corpCode.zip은 data/raw에 캐시."""
    path = RAW / "corpCode.zip"
    if not path.exists():
        r = requests.get(f"{DART}/corpCode.xml", params={"crtfc_key": key}, timeout=TIMEOUT)
        r.raise_for_status()
        if r.content[:2] != b"PK":
            raise RuntimeError(f"corpCode 응답이 ZIP이 아님: {r.content[:200]!r}")
        RAW.mkdir(parents=True, exist_ok=True)
        path.write_bytes(r.content)
    root = ET.fromstring(zipfile.ZipFile(io.BytesIO(path.read_bytes())).read("CORPCODE.xml"))
    out: dict[str, tuple[str, str]] = {}
    for e in root.iter("list"):
        sc = (e.findtext("stock_code") or "").strip()
        if sc:
            out[sc] = (e.findtext("corp_code") or "", e.findtext("corp_name") or "")
    return out


def list_disclosures(key: str, corp_code: str, bgn: str, end: str) -> list[dict]:
    items: list[dict] = []
    page = 1
    while True:
        params = {
            "crtfc_key": key,
            "corp_code": corp_code,
            "bgn_de": bgn,
            "end_de": end,
            "pblntf_ty": "I",
            "pblntf_detail_ty": "I002",
            "page_no": page,
            "page_count": 100,
        }
        d = requests.get(f"{DART}/list.json", params=params, timeout=TIMEOUT).json()
        if d.get("status") != "000":
            raise RuntimeError(f"list.json 실패 corp_code={corp_code}: {d.get('status')} {d.get('message')}")
        items.extend(d["list"])
        if page >= int(d["total_page"]):
            return items
        page += 1


def quarter_of_filing(rcept_dt: str) -> tuple[int, int]:
    dt = datetime.strptime(rcept_dt, "%Y%m%d")
    if dt.month <= 3:
        return dt.year - 1, 4
    return dt.year, (dt.month - 1) // 3


def recent_quarters(end: date, n: int = 4) -> list[tuple[int, int]]:
    y, q = quarter_of_filing(end.strftime("%Y%m%d"))
    out = []
    for _ in range(n):
        out.append((y, q))
        y, q = (y - 1, 4) if q == 1 else (y, q - 1)
    return list(reversed(out))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("stock_codes", nargs="+")
    ap.add_argument("--end", default=date.today().strftime("%Y%m%d"))
    args = ap.parse_args()

    key = api_key()
    end = datetime.strptime(args.end, "%Y%m%d").date()
    bgn = (end - timedelta(days=LOOKBACK_DAYS)).strftime("%Y%m%d")
    quarters = recent_quarters(end)
    mapping = corp_codes(key)

    header = ["stock_code", "corp_code", "corp_name"] + [f"{q}Q{y % 100:02d}" for y, q in quarters] + ["4분기 모두"]
    rows = [header]
    for sc in args.stock_codes:
        if sc not in mapping:
            rows.append([sc, "corpCode 없음", ""] + [""] * (len(quarters) + 1))
            continue
        cc, name = mapping[sc]
        found: dict[tuple[int, int], list[str]] = {}
        for it in list_disclosures(key, cc, bgn, args.end):
            nm = it["report_nm"].strip()
            if PRELIM_MARK in nm:
                entry = f"{it['rcept_dt']}:{it['rcept_no']}:{nm}"
                found.setdefault(quarter_of_filing(it["rcept_dt"]), []).append(entry)
        for k, v in found.items():
            log.info("%s %s %s", sc, k, v)
        cells = ["O" if (y, q) in found else "X" for y, q in quarters]
        rows.append([sc, cc, name] + cells + ["O" if all(c == "O" for c in cells) else "X"])

    sys.stdout.write("\n".join("| " + " | ".join(r) + " |" for r in rows) + "\n")


if __name__ == "__main__":
    main()
