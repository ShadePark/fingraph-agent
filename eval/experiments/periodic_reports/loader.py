"""Resumable, additive experiment on an already verified snapshot."""

import argparse
import hashlib
import json
import time
from datetime import datetime
from pathlib import Path

from fingraph.embed.ollama_embed import OllamaEmbedder
from fingraph.embed.periodic_reports import priority, read_parts

from .db import baseline, eval_inputs, sql

DOCS = """
SELECT json_build_array(d.rcept_no,d.rcept_dt,c.stock_code,d.kind,d.report_nm,
 EXISTS(SELECT 1 FROM chunks b WHERE b.doc_id=d.rcept_no
  AND NOT EXISTS (SELECT 1 FROM exp_parts p WHERE p.chunk_id=b.chunk_id)))
FROM disclosures d JOIN companies c USING(corp_code) WHERE kind <> 'prelim'
ORDER BY rcept_dt DESC,rcept_no DESC;
"""
CACHE = """
CREATE TABLE IF NOT EXISTS exp_vectors(digest text PRIMARY KEY, embedding vector(1024) NOT NULL);
CREATE TABLE IF NOT EXISTS exp_benchmark(id int PRIMARY KEY CHECK(id=1), stats jsonb NOT NULL);
SELECT to_json(digest) FROM exp_vectors;
"""
PUBLISH = """
WITH src AS (
 SELECT nextval(pg_get_serial_sequence('chunks','chunk_id')) AS cid,d.rcept_no,d.report_nm,
  d.rcept_dt,d.corp_code,v->>'body' AS body,v->>'section' AS section,e.digest,e.embedding
 FROM args JOIN disclosures d ON d.rcept_no=v->>'doc'
 JOIN exp_vectors e ON e.digest=v->>'digest' ORDER BY (v->>'pos')::int
), added AS (
 INSERT INTO chunks(chunk_id,doc_id,source_type,doc_name,doc_date,corp_code,text,is_synthetic,embedding)
 SELECT cid,rcept_no,'dart',report_nm,rcept_dt,corp_code,body,false,embedding FROM src
 RETURNING chunk_id
)
INSERT INTO exp_parts SELECT cid,rcept_no,section,digest FROM src JOIN added ON cid=chunk_id;
INSERT INTO exp_loaded
SELECT v->>'doc',v->>'fingerprint',count(*) FROM args GROUP BY 1,2;
DO $$ BEGIN
 IF EXISTS(SELECT FROM exp_loaded l WHERE n <> (SELECT count(*) FROM exp_parts p WHERE p.doc_id=l.doc_id))
 THEN RAISE EXCEPTION 'incomplete report'; END IF;
END $$;
"""


def sha(body):
    return hashlib.sha256(body.encode()).hexdigest()


def prepare(cache):
    docs = sql(DOCS)
    if len(docs) != 55 or sum(d[-1] for d in docs) != 1:
        raise ValueError("unexpected disclosure list")
    targets = priority(docs, eval_inputs()[0])
    order = list(dict.fromkeys([*targets.values(), *(d[0] for d in docs)]))
    work = {}
    existing = {d[0] for d in docs if d[-1]}
    for rid in order:
        if rid is None:
            continue
        parts = {}
        for section, body in read_parts(cache, rid):
            parts.setdefault(sha(body), (section, body))
        if not parts:
            raise ValueError(rid)
        work[rid] = parts
    return docs, targets, existing, work


def run(cache, deadline):
    if time.time() >= deadline:
        return
    baseline()
    docs, targets, existing, work = prepare(cache)
    cached = set(sql(CACHE))
    loaded = dict(sql("SELECT json_build_array(doc_id,content_hash) FROM exp_loaded;"))
    todo = {k: v for k, v in work.items() if k not in existing}
    distinct = {h: body for parts in todo.values() for h, (_, body) in parts.items()}
    embed = OllamaEmbedder("http://127.0.0.1:11434")
    if embed.config.model.split(":")[0] != "bge-m3":
        raise ValueError("unexpected model")

    def save(keys, benchmark=False):
        start = time.perf_counter()
        result = embed([distinct[h] for h in keys])
        duration = time.perf_counter() - start
        sql(
            "INSERT INTO exp_vectors SELECT v->>'digest',(v->>'vec')::vector FROM args ON CONFLICT DO NOTHING;",
            [dict(digest=h, vec=v) for h, v in zip(keys, result, strict=True)],
        )
        cached.update(keys)
        if benchmark:
            stats = dict(
                seconds=round(duration, 3),
                chars=[len(distinct[h]) for h in keys],
                keys=keys,
                unique=len(distinct),
                total=sum(map(len, todo.values())),
                projected_seconds=round(duration * len(distinct) / len(keys)),
            )
            sql("INSERT INTO exp_benchmark SELECT 1,v FROM args;", [stats])
            print(stats)

    if not sql("SELECT stats FROM exp_benchmark;") and time.time() < deadline:
        by_size = sorted(distinct, key=lambda h: len(distinct[h]))
        save([by_size[(2 * i + 1) * len(by_size) // 20] for i in range(10)], True)
    print("Reports:", len(docs), "priority:", len(set(targets.values())), "existing:", existing)
    for i, (rid, parts) in enumerate(todo.items(), 1):
        fingerprint = sha(json.dumps([(s, h) for h, (s, _) in parts.items()]))
        if rid in loaded:
            if loaded[rid] != fingerprint:
                raise ValueError("changed report " + rid)
            continue
        pending = [h for h in parts if h not in cached]
        for start in range(0, len(pending), 16):
            if time.time() >= deadline:
                return
            save(pending[start : start + 16])
        if time.time() >= deadline:
            return
        sql(
            PUBLISH,
            [
                dict(doc=rid, fingerprint=fingerprint, pos=j, section=s, body=b, digest=h)
                for j, (h, (s, b)) in enumerate(parts.items())
            ],
        )
        print(datetime.now().isoformat(timespec="seconds"), i, rid, len(parts), "chunks", len(cached), "vectors")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--deadline", type=datetime.fromisoformat, required=True)
    args = parser.parse_args()
    if args.deadline.tzinfo is None:
        parser.error("include time zone")
    run(args.cache, args.deadline.timestamp())
