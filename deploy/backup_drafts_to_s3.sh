#!/usr/bin/env bash
# PostgreSQL의 drafts·feedback_logs·call_quota 데이터를 S3에 일일 백업한다.
# - AWS 키는 .env에 두지 않고 EC2 IAM 역할 권한으로 업로드한다.
# - .env는 셸 코드로 실행(source/eval)하지 않고 필요한 키 값만 문자열로 안전하게 파싱한다.
# - 사용 예: bash deploy/backup_drafts_to_s3.sh

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

ENV_FILE="${ENV_FILE:-.env}"
if [ ! -f "${ENV_FILE}" ]; then
  echo "오류: ${ENV_FILE} 파일이 없습니다." >&2
  exit 1
fi

read_env_key() {
  local target_key="$1"
  local file_path="$2"
  local found=""
  local line=""
  local key=""
  local val=""

  while IFS= read -r line || [ -n "${line}" ]; do
    line="${line%$'\r'}"
    case "${line}" in
      ""|\#*) continue ;;
    esac
    if [[ "${line}" != *=* ]]; then
      continue
    fi
    key="${line%%=*}"
    key="${key#export }"
    key="${key#"${key%%[![:space:]]*}"}"
    key="${key%"${key##*[![:space:]]}"}"
    if [ "${key}" != "${target_key}" ]; then
      continue
    fi
    val="${line#*=}"
    val="${val#"${val%%[![:space:]]*}"}"
    val="${val%"${val##*[![:space:]]}"}"
    if [[ "${val}" == \"*\" && "${#val}" -ge 2 ]]; then
      val="${val:1:${#val}-2}"
    elif [[ "${val}" == \'*\' && "${#val}" -ge 2 ]]; then
      val="${val:1:${#val}-2}"
    fi
    found="${val}"
  done < "${file_path}"

  printf '%s' "${found}"
}

POSTGRES_USER="$(read_env_key POSTGRES_USER "${ENV_FILE}")"
POSTGRES_DB="$(read_env_key POSTGRES_DB "${ENV_FILE}")"
S3_BACKUP_BUCKET="$(read_env_key S3_BACKUP_BUCKET "${ENV_FILE}")"

: "${POSTGRES_USER:?POSTGRES_USER가 비어 있습니다}"
: "${POSTGRES_DB:?POSTGRES_DB가 비어 있습니다}"
: "${S3_BACKUP_BUCKET:?S3_BACKUP_BUCKET가 비어 있습니다}"

STAMP="$(date -u +%Y-%m-%d_%H%M%S)"
DAY="$(date -u +%Y-%m-%d)"
TMP_FILE="$(mktemp "/tmp/fingraph_drafts_${STAMP}_XXXXXX.sql.gz")"
trap 'rm -f "${TMP_FILE}"' EXIT

docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml exec -T postgres \
  pg_dump -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" \
  --table=drafts --table=feedback_logs --table=call_quota \
  --data-only --inserts \
  | gzip -c > "${TMP_FILE}"

S3_URI="s3://${S3_BACKUP_BUCKET}/drafts/${DAY}/drafts_${STAMP}.sql.gz"
aws s3 cp "${TMP_FILE}" "${S3_URI}" --only-show-errors
echo "S3 초안 백업 완료: ${S3_URI}"
