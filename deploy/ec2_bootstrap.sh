#!/usr/bin/env bash
# Ubuntu 24.04 LTS EC2(t3.small 기준) 초기 설치 스크립트
# - Docker Engine + Docker Compose 플러그인, AWS CLI v2, 2GB 스왑파일을 설치한다.
# - AWS 자격증명은 .env에 넣지 않고 EC2 IAM 역할(IMDSv2, hop limit=2)을 사용한다.

set -euo pipefail

SWAP_SIZE_GB="${SWAP_SIZE_GB:-2}"
SWAP_FILE="/swapfile"
APP_DIR="/opt/fingraph-agent"

echo "[1/5] 기본 패키지 업데이트 및 필수 도구 설치"
sudo apt-get update -y
sudo apt-get install -y ca-certificates curl gnupg unzip git

echo "[2/5] 스왑파일(${SWAP_SIZE_GB}GB) 설정"
if [ ! -f "${SWAP_FILE}" ]; then
  sudo fallocate -l "${SWAP_SIZE_GB}G" "${SWAP_FILE}"
  sudo chmod 600 "${SWAP_FILE}"
  sudo mkswap "${SWAP_FILE}"
  sudo swapon "${SWAP_FILE}"
  if ! grep -q "^${SWAP_FILE} " /etc/fstab; then
    echo "${SWAP_FILE} none swap sw 0 0" | sudo tee -a /etc/fstab >/dev/null
  fi
else
  echo "스왑파일이 이미 존재합니다: ${SWAP_FILE}"
fi

echo "[3/5] Docker Engine 및 Compose 플러그인 설치"
if ! command -v docker >/dev/null 2>&1; then
  sudo install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
  sudo chmod a+r /etc/apt/keyrings/docker.gpg
  # shellcheck disable=SC1091
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
  sudo apt-get update -y
  sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
sudo systemctl enable --now docker
sudo usermod -aG docker "${USER}"

echo "[4/5] AWS CLI v2 설치 (S3 초안 백업용, 자격증명은 EC2 IAM 역할 사용)"
if ! command -v aws >/dev/null 2>&1; then
  TMP_DIR="$(mktemp -d)"
  trap 'rm -rf "${TMP_DIR}"' EXIT
  ARCH="$(uname -m)"
  if [ "${ARCH}" = "aarch64" ]; then
    AWS_ZIP_URL="https://awscli.amazonaws.com/awscli-exe-linux-aarch64.zip"
  else
    AWS_ZIP_URL="https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip"
  fi
  curl -fsSL "${AWS_ZIP_URL}" -o "${TMP_DIR}/awscliv2.zip"
  unzip -q "${TMP_DIR}/awscliv2.zip" -d "${TMP_DIR}"
  sudo "${TMP_DIR}/aws/install"
fi

echo "[5/5] 애플리케이션 디렉토리 준비: ${APP_DIR}"
sudo mkdir -p "${APP_DIR}"
sudo chown "${USER}:${USER}" "${APP_DIR}"

echo "초기 설치가 완료되었습니다. docker 그룹 반영을 위해 SSH를 재접속한 뒤 배포를 진행하세요."
