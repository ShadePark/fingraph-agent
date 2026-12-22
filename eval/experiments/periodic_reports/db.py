"""Local experiment only. Send values via COPY over Docker stdin, without reading .env."""

import csv
import io
import json
import subprocess
from pathlib import Path

from fingraph.embed.ollama_embed import OllamaEmbedder

HERE = Path(__file__).resolve().parent
CONTAINER = "fingraph-agent-postgres-1"
DB = "fingraph_exp"
GUARD = """BEGIN;
DO $$ BEGIN
 IF current_database() <> 'fingraph_exp' THEN RAISE EXCEPTION 'unexpected database'; END IF;
END $$;
"""


def sql(statement, rows=()):
    """Use fixed statements only. Parameter values go in a transaction-local jsonb table."""
    stdin = io.StringIO()
    stdin.write(GUARD)
    if rows:
        stdin.write("CREATE TEMP TABLE args(v jsonb) ON COMMIT DROP;\nCOPY args FROM STDIN WITH (FORMAT csv);\n")
        writer = csv.writer(stdin, quoting=csv.QUOTE_ALL, lineterminator="\n")
        for row in rows:
            writer.writerow([json.dumps(row, ensure_ascii=False, allow_nan=False)])
        stdin.write("\\.\n")
    stdin.write(statement + "\nCOMMIT;\n")
    cmd = [
        "docker",
        "exec",
        "-i",
        CONTAINER,
        "sh",
        "-c",
        'exec psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d fingraph_exp',
    ]
    p = subprocess.run(cmd, input=stdin.getvalue().encode(), capture_output=True, timeout=120)
    if p.returncode:
        raise RuntimeError(p.stderr.decode(errors="replace")[:500])
    return [json.loads(line) for line in p.stdout.decode().splitlines() if line]


SETUP = """
CREATE TABLE IF NOT EXISTS exp_questions(
 id text PRIMARY KEY, stock text NOT NULL, cutoff date NOT NULL, related text[] NOT NULL,
 query text NOT NULL, embedding vector(1024) NOT NULL);
CREATE TABLE IF NOT EXISTS exp_parts(
 chunk_id bigint PRIMARY KEY REFERENCES chunks, doc_id text NOT NULL, section text NOT NULL,
 digest text NOT NULL, UNIQUE(doc_id,digest));
CREATE TABLE IF NOT EXISTS exp_loaded(
 doc_id text PRIMARY KEY REFERENCES disclosures, content_hash text NOT NULL, n int NOT NULL);
SELECT json_build_array((SELECT count(*) FROM chunks WHERE chunk_id NOT IN (SELECT chunk_id FROM exp_parts)),
 (SELECT count(*) FROM exp_questions), (SELECT count(*) FROM exp_parts));
"""
ADD_QUESTIONS = """
INSERT INTO exp_questions
SELECT v->>'id',v->>'stock',(v->>'as_of')::date,ARRAY(SELECT jsonb_array_elements_text(v->'related')),
       v->>'query',(v->>'embedding')::vector FROM args;
"""
SEARCH = """
SELECT json_build_object('id',q.id,'arm',mode.arm,'rank',r.rank,'chunk_id',r.chunk_id,
 'doc_id',r.doc_id,'date',r.doc_date,'title',r.doc_name,'stock',r.stock_code,
 'section',r.section,'text',r.body)
FROM exp_questions q
CROSS JOIN (VALUES ('before'), ('after')) mode(arm)
CROSS JOIN LATERAL (
 SELECT row_number() OVER (ORDER BY c.embedding <=> q.embedding,c.doc_date DESC,c.chunk_id) AS rank,
        c.chunk_id,c.doc_id,c.doc_date,c.doc_name,s.stock_code,p.section,c.text AS body
 FROM chunks c LEFT JOIN companies s ON c.corp_code=s.corp_code
 LEFT JOIN exp_parts p ON p.chunk_id=c.chunk_id
 WHERE c.doc_date <= q.cutoff AND c.embedding IS NOT NULL
   AND (s.stock_code=ANY(q.related) OR c.corp_code IS NULL)
   AND (p.chunk_id IS NULL OR (mode.arm='after' AND EXISTS
          (SELECT 1 FROM exp_loaded l WHERE l.doc_id=c.doc_id)))
 ORDER BY c.embedding <=> q.embedding,c.doc_date DESC,c.chunk_id LIMIT 6
) r ORDER BY q.id,mode.arm,r.rank;
"""


def eval_inputs():
    gold = {r["id"]: r for r in map(json.loads, Path("data/gold/eval_set.jsonl").read_text("utf8").splitlines())}
    expected = {}
    params = []
    for path in sorted(Path("eval/results").glob("*.jsonl")):
        runs = {r["id"]: r for r in map(json.loads, path.read_text("utf8").splitlines()) if not r.get("error")}
        if runs.keys() != gold.keys():
            raise ValueError(path.name)
        for key, g in sorted(gold.items()):
            rec = runs[key]
            data = rec["retrieval"]
            ids = [c["chunk_id"] for c in data["chunks"]]
            if len(ids) != 6 or expected.setdefault(key, ids) != ids or rec["as_of"] != g["as_of"]:
                raise ValueError((path.name, key))
            if path.stem == "fingraph_bedrock":
                stocks = {x[3:] for p in data["kg_paths"] for x in p if isinstance(x, str) and x.startswith("KR:")}
                stocks.add(g["stock_code"])
                params.append(
                    dict(id=key, stock=g["stock_code"], as_of=g["as_of"], related=sorted(stocks), query=data["query"])
                )
    if len(params) != 20:
        raise ValueError("expected 20 questions")
    return gold, expected, params


def retrieve():
    gold, expected, params = eval_inputs()
    hits = sql(SEARCH)
    for mode in ("before", "after"):
        for key, g in gold.items():
            rows = [r for r in hits if r["id"] == key and r["arm"] == mode]
            ids = [r["chunk_id"] for r in rows]
            if len(ids) != 6 or any(r["date"] > g["as_of"] for r in rows):
                raise ValueError((key, mode))
            if mode == "before" and ids != expected[key]:
                raise ValueError(("baseline mismatch", key, ids, expected[key]))
    return hits


def baseline():
    _, _, params = eval_inputs()
    ((n, count, parts),) = sql(SETUP)
    if n != 738:
        raise ValueError("unexpected snapshot")
    if not count:
        if parts:
            raise ValueError("missing query cache")
        embed = OllamaEmbedder("http://127.0.0.1:11434")
        for row in params:
            (row["embedding"],) = embed([row["query"]])
        sql(ADD_QUESTIONS, params)
    stored = sql("SELECT json_build_array(id,stock,cutoff,related,query) FROM exp_questions ORDER BY id;")
    if stored != [[p[x] for x in ("id", "stock", "as_of", "related", "query")] for p in params]:
        raise ValueError("input mismatch")
    hits = retrieve()
    print("Exact ordered baseline 120/120 across four saved combinations.")
    return hits


if __name__ == "__main__":
    baseline()
