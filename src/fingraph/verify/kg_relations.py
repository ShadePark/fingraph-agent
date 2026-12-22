"""모델이 쓴 Step에서 기준 기업과 2-hop 끝 기업을 직접 거래로 연결한 경우를 경고한다."""

import re

from fingraph.kg.step import aliases, path_nodes, path_tag
from fingraph.schemas import KGPath, VerifierError

_TRADE = re.compile(r"공급(?!망)|납품|계약|거래|(?:수주|발주)(?:했|한|하)")
_COMPETITION = re.compile(r"(?:공급(?:계약)?|납품|계약|수주)(?:을|를)?(?:두고|놓고)?경쟁")
_NEGATED = re.compile(r"(?:근거|사실|관계|계약|거래)(?:가|이|는|은)?없|확인되지않|체결하지않|공급하지않")
_CLAUSE = re.compile(r"[,;]|(?:하며|하고|하지만|인데|이고)")


def _key(text: str) -> str:
    return "".join(text.casefold().split())


def _direct_claim(text: str, root: str, middle: str, end: str) -> bool:
    names = {cid: tuple(map(_key, aliases(cid))) for cid in (root, middle, end)}
    for sentence in re.split(r"[.!?\n]", text):
        subject = None
        for part in _CLAUSE.split(_key(sentence)):
            # 'A의 경쟁사인 B에 C가 공급'에서 A는 거래 당사자가 아니다.
            for name in names[root]:
                part = part.replace(name + "의경쟁사", "")
            positions = {
                cid: min(hits)
                for cid, variants in names.items()
                if (hits := [part.index(n) for n in variants if n in part])
            }
            mentions = set(positions)
            if not mentions:
                continue
            # 'A는 B와 경쟁하며, C와는 공급 계약을 맺었다'의 생략된 주어는 A다.
            # 'C는 B에 공급한다'처럼 절에 양쪽이 있으면 이전 주어를 끌어오지 않는다.
            pair = mentions | {subject} if len(mentions) == 1 else mentions
            claim = _COMPETITION.sub("", part)
            if root in pair and end in pair and _TRADE.search(claim) and not _NEGATED.search(claim):
                return True
            if len(mentions) > 1 or subject is None:
                subject = min(positions, key=positions.get)
    return False


def check_kg_relations(step: str, root: str, kg_evidence: list[KGPath]) -> list[VerifierError]:
    """검증은 코드가 만든 태그를 붙이기 전에 수행한다. 경고에도 잘못된 원문을 재게시하지 않는다."""
    # 이미 렌더된 Step을 다시 점검해도 검증된 경로 태그는 거래 주장으로 세지 않는다.
    if "[근거 경로:" in step:
        for path in kg_evidence:
            step = step.replace(path_tag(root, path), "")
    for path in kg_evidence:
        a, b, c = path_nodes(root, path)
        if _direct_claim(step, a, b, c):
            return [
                VerifierError(
                    rule="source",
                    field="step",
                    text="KG 직접 거래 근거 없음",
                    detail="기준 기업과 2-hop 끝 기업 사이의 직접 공급·계약 근거가 없습니다. 확인 필요 항목만 쓰세요.",
                )
            ]
    return []
