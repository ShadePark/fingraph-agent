"""사람이 승인한 관계의 양 끝을 등록된 정규 ID로만 변환한다."""

from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from fingraph.kg.extract import ONTOLOGY, ReviewItem, approved_triples


class Entity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    canonical_id: str = Field(pattern=r"^(?:KR:\d{6}|(?:EXT|EVENT|PRODUCT|PROCESS|CUSTOMER):[A-Za-z0-9_-]+)$")
    kind: str
    aliases: tuple[str, ...] = Field(min_length=1)


@dataclass(frozen=True)
class Resolved:
    source: Entity
    target: Entity
    item: ReviewItem


def _key(name: str) -> str:
    return "".join(name.casefold().split())


class AliasIndex:
    def __init__(self, entities: list[Entity]):
        self._by_name: dict[str, Entity] = {}
        for entity in entities:
            if entity.kind not in ONTOLOGY["classes"]:
                raise ValueError(f"등록되지 않은 클래스 {entity.kind}")
            for alias in (entity.canonical_id, *entity.aliases):
                key = _key(alias)
                if not key or self._by_name.setdefault(key, entity) != entity:
                    raise ValueError(f"빈 별칭 또는 별칭 충돌: {alias}")

    @classmethod
    def load(cls, path: Path = Path("configs/entities.yaml")) -> "AliasIndex":
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return cls(TypeAdapter(list[Entity]).validate_python(data))

    def resolve(self, name: str) -> Entity | None:
        return self._by_name.get(_key(name))


def read_reviews(path: Path = Path("data/memos/review/triples.json")) -> list[ReviewItem]:
    return TypeAdapter(list[ReviewItem]).validate_json(path.read_bytes())


def normalize(items: list[ReviewItem], aliases: AliasIndex) -> tuple[list[Resolved], list[ReviewItem]]:
    edges, unresolved = [], []
    for item in approved_triples(items):
        source = aliases.resolve(item.subject)
        target = aliases.resolve(item.object)
        if not source or not target or (source.kind, target.kind) != (item.subject_type, item.object_type):
            unresolved.append(item)
        else:
            edges.append(Resolved(source, target, item))
    return edges, unresolved
