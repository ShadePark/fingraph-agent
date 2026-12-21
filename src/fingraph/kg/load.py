"""승인된 지식그래프를 한 쓰기 쿼리로 적재한다. 동적 라벨·관계 유형은 Neo4j 5.26 이상."""

from neo4j import Session

from fingraph.kg.extract import ReviewItem
from fingraph.kg.normalize import AliasIndex, Resolved, normalize

MERGE_GRAPH = """
UNWIND $rows AS row
MERGE (source {canonical_id: row.source})
SET source:$(row.source_kind), source.aliases = row.source_aliases
MERGE (target {canonical_id: row.target})
SET target:$(row.target_kind), target.aliases = row.target_aliases
MERGE (source)-[r:$(row.relation) {source_doc: row.source_doc}]->(target)
SET r.source_date = row.source_date, r.evidence = row.evidence, r.is_synthetic = row.is_synthetic
"""


def _row(edge: Resolved) -> dict:
    source, target, item = edge.source, edge.target, edge.item
    # 경쟁 관계만 저장 방향을 고정한다. 조회 시 두 방향을 모두 허용한다.
    if item.relation == "COMPETES_WITH" and source.canonical_id > target.canonical_id:
        source, target = target, source
    return {
        "source": source.canonical_id,
        "source_kind": source.kind,
        "source_aliases": list(source.aliases),
        "target": target.canonical_id,
        "target_kind": target.kind,
        "target_aliases": list(target.aliases),
        "relation": item.relation,
        "source_doc": item.source_doc,
        "source_date": item.source_date,
        "evidence": item.evidence,
        "is_synthetic": item.is_synthetic,
    }


def load_review(session: Session, items: list[ReviewItem], aliases: AliasIndex) -> list[ReviewItem]:
    """미등록 또는 유형이 다른 승인 항목은 호출자에게 검토 목록으로 반환한다."""
    edges, unresolved = normalize(items, aliases)
    if edges:
        session.run(MERGE_GRAPH, rows=[_row(edge) for edge in edges]).consume()
    return unresolved
