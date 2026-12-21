"""Phase 3: 검토 승인된 트리플(data/memos/review/triples.json)을 Neo4j Aura에 MERGE 적재한다.

사용: python scripts/load_kg.py
- approved 항목만, 별칭 사전(configs/entities.yaml)에 없는 이름은 적재하지 않고 목록으로 출력(SPEC 5장)
- 두 번 적재해 노드·관계 수가 그대로인지 확인한다(SPEC 14 MERGE 멱등성)
"""

import sys

from dotenv import load_dotenv

from fingraph.db.graph import open_driver
from fingraph.kg.extract import approved_triples
from fingraph.kg.load import load_review
from fingraph.kg.normalize import AliasIndex, read_reviews

COUNT = """
MATCH (n) WHERE NOT n:Heartbeat
OPTIONAL MATCH (n)-[r]->()
RETURN count(DISTINCT n) AS nodes, count(r) AS rels
"""


def main() -> None:
    load_dotenv()
    sys.stdout.reconfigure(encoding="utf-8")
    items = approved_triples(read_reviews())
    aliases = AliasIndex.load()
    with open_driver() as driver, driver.session() as session:
        counts = []
        for attempt in (1, 2):
            unresolved = load_review(session, items, aliases)
            counts.append(session.run(COUNT).single().data())
            print(f"적재 {attempt}회차: 승인 {len(items)}건, 미적재(검토 목록) {len(unresolved)}건 → {counts[-1]}")
        for item in unresolved:
            print(f"  미적재: {item.source} -{item.relation}-> {item.target} ({item.source_doc})")
    if counts[0] != counts[1]:
        raise SystemExit(f"MERGE 재적재 후 수가 달라짐: {counts}")
    print("MERGE 멱등성 확인: 두 번 적재 후 노드·관계 수 동일")


if __name__ == "__main__":
    main()
