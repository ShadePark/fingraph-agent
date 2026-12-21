"""검증된 KGPath에서만 Step 관계 문장과 방향이 있는 근거 태그를 만든다."""

from functools import cache

from fingraph.kg.normalize import AliasIndex
from fingraph.schemas import KGEdge, KGPath

# 모델이 관계 서술을 점검 문구에 섞지 못하도록 프롬프트와 같은 주제만 허용한다.
STEP_TOPICS = (
    "수주 흐름",
    "수요 변화",
    "생산 일정",
    "출하 동향",
    "재고 추이",
    "수율 변화",
    "설비 투자 일정",
    "장비 반입 일정",
    "가동률 변화",
    "점유율 변화",
    "실적 영향",
)
FALLBACK = "추가 확인 필요."


@cache
def _index() -> AliasIndex:
    return AliasIndex.load()


def aliases(cid: str) -> tuple[str, ...]:
    entity = _index().resolve(cid)
    return (cid, *entity.aliases) if entity else (cid,)


def _name(cid: str) -> str:
    return next((name for name in aliases(cid)[1:] if not name.isdigit()), cid)


def path_nodes(root: str, path: KGPath) -> tuple[str, str, str]:
    """retrieve_kg가 연결성과 기준일을 확인한 경로를 탐색 순서로 읽는다."""
    first, second = path.edges
    middle = first.target if first.source == root else first.source
    end = second.target if second.source == middle else second.source
    return root, middle, end


def _fact(edge: KGEdge) -> str:
    source, target = _name(edge.source), _name(edge.target)
    if edge.relation == "COMPETES_WITH":
        return f"{source} 측은 {target} 측과 경쟁한다."
    if edge.relation == "SUPPLIES_TO":
        return f"{source} 측이 {target} 측에 공급한다."
    return f"{source} 요인이 {target}에 영향을 준다."


def _link(edge: KGEdge, left: str) -> str:
    if edge.relation == "COMPETES_WITH":
        return "—경쟁—"
    label = "공급" if edge.relation == "SUPPLIES_TO" else "영향"
    return f"—{label}→" if edge.source == left else f"←{label}—"


def path_tag(root: str, path: KGPath) -> str:
    a, b, c = path_nodes(root, path)
    first, second = path.edges
    mark = " · 가상" if first.is_synthetic or second.is_synthetic else ""
    return f"[근거 경로: {_name(a)} {_link(first, a)} {_name(b)} {_link(second, b)} {_name(c)}{mark}]"


def render_step(model_step: str, root: str, kg_evidence: list[KGPath]) -> str:
    """모델 원문을 그대로 붙이지 않는다. 마지막 재시도에도 잘못된 관계가 남을 수 있다."""
    candidate = " ".join(model_step.split()).removesuffix(".")
    check = candidate + "." if candidate in {f"{topic} 확인 필요" for topic in STEP_TOPICS} else FALLBACK
    if not kg_evidence:
        return check
    facts = dict.fromkeys(
        ("[가상 관계] " if edge.is_synthetic else "") + _fact(edge) for path in kg_evidence for edge in path.edges
    )
    tags = dict.fromkeys(path_tag(root, path) for path in kg_evidence)
    return "  \n".join([" ".join([*facts, check]), *tags])
