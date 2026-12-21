"""Phase 0: 로컬 Qwen 1건 추론 시간 측정과 평가 소요 시간 추정.

- 초안 1건과 비슷한 크기로 측정한다: 입력은 숫자 없는 채움 문장(약 FILL_TOKENS 토큰),
  출력은 DraftOutput 형태 JSON 스키마, num_predict=1500(SPEC 6.1 max_tokens 기본값).
- 응답 필드(eval_count, eval_duration 등, 단위 ns)는 2026-12-21 실제 /api/chat 응답으로 확인했다.
- 추정: 문항 20개. Baseline은 1회 호출, FinGraph는 1~3회 호출(재생성 최대 2회).
"""

from __future__ import annotations

import json
import logging
import os
import sys

import requests
from dotenv import load_dotenv

MODEL = "qwen2.5:7b"
NUM_CTX = 8192
NUM_PREDICT = 1500
FILL_SENTENCE = "반도체 업황과 고객사 투자 계획에 관한 공시 본문 문장이다. "
FILL_REPEAT = 250  # 2026-12-21 측정: prompt_eval_count 6319 토큰(한국어라 예상보다 큼)
N_QUESTIONS = 20
MAX_CALLS_FINGRAPH = 3
NS = 1e9
TIMEOUT = 1800

DRAFT_SCHEMA = {
    "type": "object",
    "properties": {
        "signal": {"type": "string"},
        "key": {"type": "string"},
        "key_source_ids": {"type": "array", "items": {"type": "string"}},
        "step": {"type": "string"},
        "context": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "source_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["text", "source_ids"],
            },
        },
    },
    "required": ["signal", "key", "key_source_ids", "step", "context"],
}

log = logging.getLogger("time_local_llm")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    load_dotenv()
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
    user = (
        "아래 자료로 실적 코멘트 요약을 JSON으로 써라. context는 3줄, 각 줄 source_ids는 ['DOC1'].\n\n"
        + FILL_SENTENCE * FILL_REPEAT
    )
    body = {
        "model": MODEL,
        "stream": False,
        "messages": [
            {"role": "system", "content": "너는 리서치 보조다. 한국어로 쓴다."},
            {"role": "user", "content": user},
        ],
        "format": DRAFT_SCHEMA,
        "options": {"temperature": 0, "num_predict": NUM_PREDICT, "num_ctx": NUM_CTX},
    }
    r = requests.post(f"{host}/api/chat", json=body, timeout=TIMEOUT)
    r.raise_for_status()
    d = r.json()
    json.loads(d["message"]["content"])  # 구조화 출력이 JSON으로 파싱되는지 확인

    prompt_s = d["prompt_eval_duration"] / NS
    eval_s = d["eval_duration"] / NS
    per_call = (d["total_duration"] - d["load_duration"]) / NS
    lo = N_QUESTIONS * (1 + 1) * per_call
    hi = N_QUESTIONS * (1 + MAX_CALLS_FINGRAPH) * per_call
    lines = [
        f"model={MODEL} num_ctx={NUM_CTX} done_reason={d['done_reason']}",
        f"load {d['load_duration'] / NS:.1f}s",
        f"input  {d['prompt_eval_count']} tok / {prompt_s:.1f}s = {d['prompt_eval_count'] / prompt_s:.1f} tok/s",
        f"output {d['eval_count']} tok / {eval_s:.1f}s = {d['eval_count'] / eval_s:.1f} tok/s",
        f"1건(모델 로드 제외) {per_call:.1f}s",
        f"Qwen 평가 추정(Baseline 20 + FinGraph 20): {lo / 60:.0f}~{hi / 60:.0f}분",
    ]
    sys.stdout.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
