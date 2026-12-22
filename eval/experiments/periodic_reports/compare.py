"""Evaluate the frozen questions with and without the added reports. No model calls."""

import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path

from .db import HERE, SEARCH, eval_inputs, retrieve, sql
from .loader import prepare, sha

# Use the stated quarter, including amendments and early preliminary releases.
# Before the first target period older preliminary filings can never be current.
PERIODS = """
SELECT json_build_array(d.rcept_no,substring(string_agg(c.text,' ' ORDER BY c.chunk_id)
 from '당기실적[ |]+([0-9]{4}-[0-9]{2}-[0-9]{2})'))
FROM disclosures d JOIN chunks c ON d.rcept_no=c.doc_id
WHERE d.kind='prelim' AND d.rcept_dt >= (SELECT min(cutoff) FROM exp_questions) - 90
GROUP BY d.rcept_no;
"""
# Run the very same top-k SQL against self-queries from each loaded report.
BOUNDARY = (
    """
WITH samples AS (
 SELECT DISTINCT ON (c.doc_id) c.doc_id, d.rcept_dt, s.stock_code, c.embedding
 FROM chunks c JOIN disclosures d ON d.rcept_no=c.doc_id JOIN companies s ON s.corp_code=c.corp_code
 WHERE d.kind <> 'prelim' ORDER BY c.doc_id, c.chunk_id
), exp_questions AS (
 SELECT doc_id || ':' || delta AS id, rcept_dt-delta AS cutoff,
        ARRAY[stock_code::text] AS related,embedding
 FROM samples CROSS JOIN (VALUES (0),(1)) t(delta)
)
"""
    + SEARCH
)
AUDIT = """
SELECT json_build_array(c.doc_id,c.chunk_id,p.section,p.digest,c.doc_date=d.rcept_dt,
 c.corp_code=d.corp_code AND NOT c.is_synthetic AND c.source_type='dart' AND c.embedding IS NOT NULL,
 encode(sha256(convert_to(c.text,'UTF8')),'hex'))
FROM exp_parts p JOIN chunks c USING(chunk_id,doc_id) JOIN disclosures d ON d.rcept_no=c.doc_id
ORDER BY c.chunk_id;
"""


def check_dates(reports):
    visible = set()
    for hit in sql(BOUNDARY):
        if hit["arm"] != "after":
            continue
        rid, delta = hit["id"].split(":")
        if hit["date"] > reports[rid] or (delta == "1" and hit["date"] == reports[rid]):
            raise ValueError(("future leak", hit["id"], hit["doc_id"]))
        if hit["doc_id"] == rid:
            visible.add(rid)
    if visible != set(reports):
        raise ValueError(("missing same-day reports", set(reports) - visible))
    print("As-of self-query checks, day before and day of filing:", len(visible))


def inventory(cache):
    docs, targets, existing, work = prepare(cache)
    loaded = {rid: (n, h) for rid, n, h in sql("SELECT json_build_array(doc_id,n,content_hash) FROM exp_loaded;")}
    actual = {}
    for rid, cid, s, h, date_ok, metadata_ok, text_hash in sql(AUDIT):
        if not date_ok or not metadata_ok or h != text_hash:
            raise ValueError(("metadata", cid))
        actual.setdefault(rid, []).append((s, h))
    if loaded.keys() != actual.keys():
        raise ValueError("missing or partial report")
    rows = []
    for rid, dt, code, _, name, _ in docs:
        parts = [(s, h) for h, (s, _) in work[rid].items()]
        counts = Counter(s for s, _ in parts)
        if rid in loaded:
            if actual[rid] != parts or loaded[rid] != (len(parts), sha(json.dumps(parts))):
                raise ValueError(("unexpected parts", rid))
        rows.append(
            dict(
                doc_id=rid,
                receipt_date=dt,
                stock_code=code,
                title=name,
                local_xml=1,
                priority_for=" ".join(k for k, v in targets.items() if v == rid),
                section_II=counts["II"],
                section_IV=counts["IV"],
                added=len(actual.get(rid, [])),
                status="기존" if rid in existing else "추가" if rid in loaded else "미적재",
            )
        )
    return targets, {r["doc_id"]: r for r in rows}


def periods(reports):
    result = {}
    for rid, r in reports.items():
        year, month = re.search(r"\((\d{4})\.(\d{2})\)", r["title"]).groups()
        result[rid] = f"{year}Q{int(month) // 3}"
    for rid, dt in sql(PERIODS):
        if not dt:
            raise ValueError(("unknown preliminary quarter", rid))
        result[rid] = f"{dt[:4]}Q{(int(dt[5:7]) - 1) // 3 + 1}"
    return result


def metrics(before, after):
    def ids(rows, col):
        return {r[col] for r in rows if r["current"]}

    old, new = ids(before, "doc_id"), ids(after, "doc_id")
    old_ids, new_ids = ids(before, "chunk_id"), ids(after, "chunk_id")
    return dict(
        current_chunks_before=len(old_ids),
        current_chunks_after=len(new_ids),
        lost_chunks=len(old_ids - new_ids),
        lost_chunk_ids=" ".join(map(str, sorted(old_ids - new_ids))),
        current_docs_before=len(old),
        current_docs_after=len(new),
        lost_docs=len(old - new),
        lost_receipts=" ".join(sorted(old - new)),
        all_current_lost=int(bool(old) and not new),
    )


def write(name, rows):
    with (HERE / name).open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def reviewed(hits):
    """Original 120 reviewed in retrieval_diagnosis.md. Check manual additions by quote."""
    with (HERE / "review.csv").open(encoding="utf-8-sig") as f:
        notes = list(csv.DictReader(f))
    result = {}
    for hit in hits:
        if not hit["section"]:
            continue
        matches = [
            n
            for n in notes
            if n["id"] == hit["id"]
            and n["doc_id"] == hit["doc_id"]
            and n["receipt_date"] == hit["date"]
            and n["quote"]
            and n["quote"] in hit["text"]
        ]
        if len(matches) != 1 or matches[0]["cause"] not in {"당분기", "직전분기", "기타과거", "제외"}:
            raise ValueError(("review required", hit["id"], hit["doc_id"], hit["rank"]))
        result[hit["id"], hit["chunk_id"]] = matches[0]["cause"]
    return result


def compare(cache):
    gold, _, _ = eval_inputs()
    targets, reports = inventory(cache)
    check_dates({rid: r["receipt_date"] for rid, r in reports.items() if r["status"] != "미적재"})
    labels = periods(reports)
    hits = retrieve()
    causes = reviewed(hits)
    rankings, table = [], []
    for key, g in sorted(gold.items()):
        period = f"{g['fy']}Q{g['q']}"
        target = reports[targets[key]]
        source = g["sources_detail"]["cur"]["rcept_no"]
        if labels[source] != period:
            raise ValueError(("period mismatch", key))
        arms = {}
        for arm in ("before", "after"):
            rows = []
            for hit in hits:
                if hit["id"] != key or hit["arm"] != arm:
                    continue
                rid = hit["doc_id"]
                current = hit["stock"] == g["stock_code"] and labels.get(rid) == period
                rows.append(
                    dict(
                        id=key,
                        arm=arm,
                        rank=hit["rank"],
                        chunk_id=hit["chunk_id"],
                        doc_id=rid,
                        receipt_date=hit["date"],
                        stock_code=hit["stock"],
                        title=hit["title"],
                        added_section=hit["section"],
                        current=int(current),
                        exact_source=int(rid == source),
                        cause=causes.get((key, hit["chunk_id"]), "제외"),
                    )
                )
            rankings.extend(rows)
            arms[arm] = rows
        before, after = arms["before"], arms["after"]
        table.append(
            dict(
                id=key,
                stock_code=g["stock_code"],
                period=period,
                as_of=g["as_of"],
                latest_report=targets[key],
                latest_receipt=target["receipt_date"],
                latest_status=target["status"],
                latest_in_top6=int(any(r["doc_id"] == targets[key] for r in after)),
                added_in_top6=sum(bool(r["added_section"]) for r in after),
                **{
                    f"{name}_cause_{arm}": int(any(r["cause"] == label for r in group))
                    for name, label in (("current", "당분기"), ("previous", "직전분기"), ("older", "기타과거"))
                    for arm, group in arms.items()
                },
                **metrics(before, after),
                gold_doc=source,
                gold_before=sum(r["exact_source"] for r in before),
                gold_after=sum(r["exact_source"] for r in after),
            )
        )
    write("inventory.csv", list(reports.values()))
    write("ranking.csv", rankings)
    write("comparison.csv", table)
    print(
        len(rankings),
        "ranks,",
        sum(r["added_in_top6"] for r in table),
        "new hits,",
        sum(r["lost_chunks"] for r in table),
        "lost current hits",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, required=True)
    compare(parser.parse_args().cache)
