from datetime import date
from unittest.mock import Mock

import pytest

from fingraph.kg.normalize import AliasIndex, normalize, read_reviews
from fingraph.kg.query import GraphSearch


@pytest.fixture
def search():
    # SYN_001~003.md 승인 관계만 사용한다. 저장된 방향을 유지한 채 두 방향으로 경로를 열거한다.
    edges, _ = normalize(read_reviews(), AliasIndex.load())

    def other(edge, node):
        a, b = edge.source.canonical_id, edge.target.canonical_id
        return b if a == node else a if b == node else None

    def record(edge):
        return dict(
            source=edge.source.canonical_id,
            target=edge.target.canonical_id,
            relation=edge.item.relation,
            source_date=edge.item.source_date.isoformat(),
            source_doc=edge.item.source_doc,
            evidence=edge.item.evidence,
            is_synthetic=edge.item.is_synthetic,
        )

    def run(query, **params):
        assert "(c:Company {canonical_id: $cid})-[r1]-(x)-[r2]-(y)" in query
        assert "r1.source_date <= date($as_of)" in query
        assert "r2.source_date <= date($as_of)" in query
        assert "NOT x:Heartbeat" in query and "NOT y:Heartbeat" in query and "y <> c" in query
        assert "startNode(" in query and "endNode(" in query
        assert "ORDER BY r1.source_date DESC, r2.source_date DESC" in query
        assert "LIMIT $limit" in query
        assert "WITH x, y, head(collect(" in query
        cutoff = date.fromisoformat(params["as_of"])
        c = params["cid"]
        paths = []
        for first in edges:
            x = other(first, c)
            if not x or first.item.source_date > cutoff:
                continue
            for second in edges:
                y = other(second, x)
                if y and y != c and second.item.source_date <= cutoff:
                    paths.append({"edges": [record(first), record(second)]})
        paths.sort(key=lambda path: [e["source_date"] for e in path["edges"]], reverse=True)
        return paths[: params["limit"]]

    session = Mock()
    session.run.side_effect = run
    return GraphSearch(session)


def test_kg_excludes_future_first_hop(search):
    # SYN_002-01 → SYN_001-02
    assert not search("KR:240810", date(2026, 6, 16), 20)
    assert search("KR:240810", date(2026, 6, 17), 20)


def test_kg_excludes_future_second_hop(search):
    # SYN_001-02 → SYN_002-01
    assert not search("KR:000660", date(2026, 6, 16), 20)
    assert search("KR:000660", date(2026, 6, 17), 20)


def test_competes_with_is_bidirectional_and_preserves_supply_direction(search):
    # SYN_001-02 양쪽에서 출발. 두 번째 공급 관계는 역방향으로 탐색해도 공급사가 source다.
    for start, supplier in (("KR:005930", "KR:042700"), ("KR:000660", "KR:240810")):
        (path,) = search(start, date(2026, 6, 17), 20)
        a, b = path.edges
        assert (a.source, a.relation, a.target) == ("KR:000660", "COMPETES_WITH", "KR:005930")
        assert b.source == supplier and b.relation == "SUPPLIES_TO"
        assert b.target != start
        assert a.is_synthetic and b.is_synthetic


def test_kg_limit_and_second_hop_reverse_competition(search):
    # SYN_002-01 → SYN_001-02 (역방향), SYN_003-01도 공개된 날
    (path,) = search("KR:240810", date(2026, 6, 17), 1)
    assert path.edges[1].relation == "COMPETES_WITH"
    assert path.edges[1].source_doc == "SYN_001.md"
    (newest,) = search("KR:240810", date(2026, 9, 16), 1)
    assert newest.edges[1].source_doc == "SYN_003.md"
