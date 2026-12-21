import pytest

from fingraph.kg.normalize import AliasIndex, normalize, read_reviews


def test_review_decisions():
    items = read_reviews()
    assert len(items) == 6 and all(t.status == "approved" for t in items)
    # 검토 ID SYN_003-02, 조성 변경은 사건
    assert next(t for t in items if t.review_id == "SYN_003-02").subject_type == "Event"


def test_aliases_resolve_to_same_canonical_id():
    aliases = AliasIndex.load()
    # SYN_001.md 공급 대상
    entity = aliases.resolve("000660")
    assert entity.canonical_id == "KR:000660"
    assert len(entity.aliases) >= 4
    for name in entity.aliases:
        assert aliases.resolve("  ".join(name.swapcase())) == entity


def test_duplicate_alias_mapping_rejected():
    a, b = (AliasIndex.load().resolve(code) for code in ("042700", "000660"))
    with pytest.raises(ValueError, match="별칭"):
        AliasIndex([a, b.model_copy(update={"aliases": a.aliases})])


def test_normalize_all_approved():
    edges, unresolved = normalize(read_reviews(), AliasIndex.load())
    assert not unresolved and len(edges) == 6
    assert edges[0].source.canonical_id == "KR:042700"  # SYN_001.md
    assert edges[-1].source.kind == "Event"  # SYN_003.md


def test_unknown_alias_goes_to_review():
    item = read_reviews()[0]
    unknown = item.model_copy(update={"subject": "?"})
    wrong_type = item.model_copy(update={"object_type": "Event"})
    edges, unresolved = normalize([unknown, wrong_type], AliasIndex.load())
    assert not edges
    assert unresolved == [unknown, wrong_type]


def test_pending_and_rejected_never_normalized():
    items = [read_reviews()[0].model_copy(update={"status": state}) for state in ("pending", "rejected")]
    assert normalize(items, AliasIndex.load()) == ([], [])
