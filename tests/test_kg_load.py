from unittest.mock import Mock

from fingraph.kg.load import load_review
from fingraph.kg.normalize import AliasIndex, read_reviews


def test_merge_reload_is_idempotent():
    # SYN_001~003.md 승인 관계, Neo4j의 MERGE 키로 노드·관계 집합을 모사한다.
    nodes, edges = set(), set()

    def simulate(query, **params):
        assert "CREATE" not in query
        for name in ("source", "target"):
            assert f"MERGE ({name} {{canonical_id: row.{name}}})" in query
        assert "MERGE (source)-[r:$(row.relation) {source_doc: row.source_doc}]->(target)" in query
        for row in params["rows"]:
            nodes.update([row["source"], row["target"]])
            edges.add((row["source"], row["target"], row["relation"], row["source_doc"]))
        return Mock()

    session = Mock()
    session.run.side_effect = simulate
    items = read_reviews()
    for _ in range(2):
        assert load_review(session, items, AliasIndex.load()) == []
        assert (len(nodes), len(edges)) == (9, 6)


def test_merge_preserves_evidence_and_direction():
    session = Mock()
    items = read_reviews()
    load_review(session, items, AliasIndex.load())
    query = session.run.call_args.args[0]
    for name in ("evidence", "is_synthetic", "source_date"):
        assert f"r.{name} = row.{name}" in query
    for row, item in zip(session.run.call_args.kwargs["rows"], items, strict=True):
        assert row["source_doc"] == item.source_doc
        assert row["source_date"] == item.source_date
        assert row["is_synthetic"] and row["evidence"] == item.evidence
        assert row["source"] not in query
    # SYN_001-01, 공급 방향 보존
    first = session.run.call_args.kwargs["rows"][0]
    assert (first["source"], first["target"]) == ("KR:042700", "KR:000660")


def test_skip_unapproved_and_unresolved():
    session = Mock()
    item = read_reviews()[0]
    unknown = item.model_copy(update={"object": "?"})
    pending = item.model_copy(update={"status": "pending"})
    assert load_review(session, [pending, unknown], AliasIndex.load()) == [unknown]
    session.run.assert_not_called()


def test_competition_has_one_storage_direction():
    # SYN_001-02
    session = Mock()
    item = read_reviews()[1]
    reverse = item.model_copy(update={"subject": item.object, "object": item.subject})
    load_review(session, [item, reverse], AliasIndex.load())
    a, b = session.run.call_args.kwargs["rows"]
    assert a == b
