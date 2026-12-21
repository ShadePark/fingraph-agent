"""수치 추출에서 빼는 표현 (SPEC 7장 오탐 방지). 이 패턴에 걸린 부분은 추출 전에 지운다.

단위 없는 숫자는 애초에 추출하지 않으므로, 여기에는 숫자와 단위처럼 보일 수 있는 고유 표기만 둔다.
"""

import re

PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b[1-4]Q\d{2}P?\b"),  # 분기 라벨: 3Q26, 3Q26P
    re.compile(r"\d{4}\s*년"),  # 연도: 2026년
    re.compile(r"[1-4]\s*분기"),  # 3분기
    re.compile(r"\b(?:HBM\d+E?|(?:LP)?DDR\d+X?|GDDR\d+)\b", re.IGNORECASE),  # 제품명: HBM4, HBM3E, DDR5
    re.compile(r"\b\d+[a-z]\b"),  # 공정명: 1c, 1b
    re.compile(r"\d+\s*단"),  # 적층 수: 321단, 12단
    re.compile(r"\d+\s*(?:줄|회|차|번째|가지)"),  # 순서·횟수: 3줄, 2회
)


def mask(text: str) -> str:
    """패턴에 걸린 부분을 같은 길이의 공백으로 바꾼다(다른 숫자의 위치·경계는 유지)."""
    for pattern in PATTERNS:
        text = pattern.sub(lambda m: " " * len(m.group(0)), text)
    return text
