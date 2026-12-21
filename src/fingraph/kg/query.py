"""SPEC §5. 경쟁 관계를 포함해 두 방향을 탐색하고 각 관계의 저장 방향을 유지한다."""

from datetime import date

from neo4j import Session

from fingraph.schemas import KGPath

TWO_HOP = """
MATCH (c:Company {canonical_id: $cid})-[r1]-(x)-[r2]-(y)
WHERE NOT x:Heartbeat AND NOT y:Heartbeat AND y <> c
  AND r1.source_date <= date($as_of) AND r2.source_date <= date($as_of)
WITH x, y, r1, r2
ORDER BY r1.source_date DESC, r2.source_date DESC, r1.source_doc, r2.source_doc
WITH x, y, head(collect([r1, r2])) AS pair
WITH x, y, pair[0] AS r1, pair[1] AS r2
ORDER BY r1.source_date DESC, r2.source_date DESC, x.canonical_id, y.canonical_id
LIMIT $limit
RETURN [rel IN [r1, r2] | {
  source: startNode(rel).canonical_id, relation: type(rel), target: endNode(rel).canonical_id,
  source_doc: rel.source_doc, source_date: toString(rel.source_date),
  evidence: rel.evidence, is_synthetic: rel.is_synthetic
}] AS edges
"""


class GraphSearch:
    def __init__(self, session: Session):
        self.session = session

    def __call__(self, canonical_id: str, as_of: date, limit: int) -> list[KGPath]:
        if limit <= 0:
            return []
        records = self.session.run(TWO_HOP, cid=canonical_id, as_of=as_of.isoformat(), limit=limit)
        return [KGPath.model_validate({"edges": row["edges"]}) for row in records]
