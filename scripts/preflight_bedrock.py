"""Phase 0 사전 점검: Bedrock Converse가 응답하는 모델 ID를 찾는다.

사용: python scripts/preflight_bedrock.py <model_id> [<model_id> ...]
자격 증명은 .env의 AWS_ACCESS_KEY_ID·AWS_SECRET_ACCESS_KEY·AWS_REGION에서 boto3가 읽는다.
키 값은 출력하지 않는다. 첫 성공 응답은 필드 확인용으로 원본 JSON(ResponseMetadata 제외)을 출력한다.
"""

import argparse
import json
import os
import sys
import time

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from dotenv import load_dotenv

PROMPT = "한 단어로만 답하세요. 대한민국의 수도는?"
MAX_TOKENS = 32


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("model_ids", nargs="+")
    args = parser.parse_args()

    load_dotenv()
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_REGION"):
        if not os.environ.get(name, "").strip():
            raise SystemExit(f"환경변수 {name} 없음 (.env 확인)")

    client = boto3.client("bedrock-runtime", region_name=os.environ["AWS_REGION"])
    dumped = False
    for model_id in args.model_ids:
        start = time.perf_counter()
        try:
            resp = client.converse(
                modelId=model_id,
                messages=[{"role": "user", "content": [{"text": PROMPT}]}],
                inferenceConfig={"maxTokens": MAX_TOKENS, "temperature": 0.0},
            )
        except ClientError as e:
            err = e.response.get("Error", {})
            sys.stdout.write(f"FAIL {model_id}: {err.get('Code')} - {err.get('Message')}\n")
            continue
        except BotoCoreError as e:
            sys.stdout.write(f"FAIL {model_id}: {type(e).__name__}\n")
            continue
        elapsed = time.perf_counter() - start
        text = "".join(c.get("text", "") for c in resp["output"]["message"]["content"])
        sys.stdout.write(f"OK   {model_id}: {text!r} ({elapsed:.1f}s, usage={resp['usage']})\n")
        if not dumped:
            body = {k: v for k, v in resp.items() if k != "ResponseMetadata"}
            sys.stdout.write(json.dumps(body, ensure_ascii=False, indent=2) + "\n")
            dumped = True


if __name__ == "__main__":
    main()
