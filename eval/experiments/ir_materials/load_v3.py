"""IR 원인·전망 청크를 draft_v3 복사본 DB(fingraph_v3)에 적재한다. 운영 DB에는 쓰지 않는다.

원본은 --raw-root(예: Antigravity 작업 폴더 fg-knowledge)의 manifest local_file을 읽기만 한다.
본문은 DB에만 넣고, 적재 기록 CSV에는 메타와 글자 수만 남긴다(원본·전문은 Git에 넣지 않음).

사용: POSTGRES_DB=fingraph_v3 PYTHONPATH="src;." \
      python -m eval.experiments.ir_materials.load_v3 --raw-root <IR 원본이 있는 작업 폴더>
"""

import argparse
import csv
import json
import logging
import re
from dataclasses import asdict
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from eval.experiments.ir_materials.extractor import HERE, extract_html_press_release, extract_row, load_manifest
from eval.experiments.ir_materials.pdf_text import extract_pdf_pages
from fingraph.config import db_params
from fingraph.embed.ollama_embed import OllamaEmbedder
from fingraph.ingest.ir_chunks import IrItem, plan_chunks, skip_reason

log = logging.getLogger(__name__)
ALLOWED_DB = "fingraph_v3"
MIN_HANGUL_RATIO = 0.3  # 추출 텍스트의 한글 비율이 이보다 낮으면 PDF 해석 실패로 보고 멈춘다
REPORT = HERE / "v3_load.csv"

INSERT_SQL = """
INSERT INTO chunks (doc_id, source_type, doc_name, doc_date, corp_code, text, is_synthetic, embedding,
                    ir_quarter, ir_page, ir_label, ir_doc_type)
VALUES (%s, 'ir', %s, %s, %s, %s, FALSE, %s::vector, %s, %s, %s, %s)
"""


def _has_hangul_pages(path: Path) -> bool:
    """원인·전망 항목이 0개일 때 PDF 해석 실패(모든 쪽에 한글 없음)와 분류 결과 0개를 구분한다."""
    if path.suffix.lower() == ".pdf":
        pages = extract_pdf_pages(path)
    else:
        _, pages = extract_html_press_release(path.read_text(encoding="utf-8", errors="replace"))
    return any(re.search(r"[가-힣]", p.text) for p in pages)


def _check_extraction(row, items: list[IrItem]) -> None:
    """빈 결과나 깨진 글자를 조용히 넣지 않는다(리뷰 권고)."""
    text = "".join(i.text for i in items)
    letters = re.findall(r"[가-힣A-Za-z]", text)
    hangul = re.findall(r"[가-힣]", text)
    if not items or not letters or len(hangul) / len(letters) < MIN_HANGUL_RATIO:
        raise RuntimeError(f"추출 결과 이상: {row.company} {row.quarter} {row.doc_type} 항목 {len(items)}개")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-root", type=Path, required=True, help="manifest local_file 기준 폴더(읽기만 함)")
    args = ap.parse_args()
    params = db_params()
    if params["dbname"] != ALLOWED_DB and not params["dbname"].endswith("_test"):
        raise SystemExit(f"IR 적재는 {ALLOWED_DB} 또는 *_test DB에서만 한다")

    report, planned = [], []
    for row in load_manifest():
        fields = asdict(row)
        if reason := skip_reason(fields):
            report.append({**_meta(fields), "status": f"제외: {reason}", "chunks": 0, "chars": 0})
            continue
        summary = extract_row(row, repo_root=args.raw_root)
        if summary is None:
            raise RuntimeError(f"원본 파일을 읽지 못함: {row.local_file}")
        items = [IrItem(i.page, "원인", i.text) for i in summary.change_reasons]
        items += [IrItem(i.page, "전망", i.text) for i in summary.outlook]
        if not items:
            if not _has_hangul_pages(args.raw_root / row.local_file):
                raise RuntimeError(f"추출 결과 이상(한글 없음): {row.company} {row.quarter} {row.doc_type}")
            report.append({**_meta(fields), "status": "적재 없음: 원인·전망 항목 0개", "chunks": 0, "chars": 0})
            continue
        _check_extraction(row, items)
        chunks = plan_chunks(fields, items)
        planned += chunks
        report.append({**_meta(fields), "status": "적재", "chunks": len(chunks),
                       "chars": sum(len(c.text) for c in chunks)})  # fmt: skip

    embed = OllamaEmbedder()
    with psycopg.connect(**params) as conn:
        corp = dict(conn.execute("SELECT stock_code, corp_code FROM companies").fetchall())
        vectors = embed([c.text for c in planned]) if planned else []
        with conn.transaction():
            conn.execute("DELETE FROM chunks WHERE source_type = 'ir'")  # 같은 규칙으로 다시 적재할 수 있게
            for c, vec in zip(planned, vectors, strict=True):
                vector = json.dumps(vec, allow_nan=False)
                conn.execute(INSERT_SQL, (c.doc_id, c.doc_name, c.doc_date, corp[c.stock_code], c.text, vector,
                                          c.quarter, c.page, c.label, c.doc_type))  # fmt: skip
    with REPORT.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(report[0]))
        w.writeheader()
        w.writerows(report)
    log.info("IR 청크 %d개 적재, 기록 %s", len(planned), REPORT)


def _meta(fields: dict[str, str]) -> dict[str, str]:
    keys = ("company", "stock_code", "quarter", "doc_type", "published_date", "date_source")
    return {k: fields[k] for k in keys}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    load_dotenv()
    main()
