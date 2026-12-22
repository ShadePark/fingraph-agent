# FinGraph-Agent EC2 배포 가이드 (Phase 7)

이 문서는 Ubuntu EC2 인스턴스(`t3.medium` + 스왑 4GB, SPEC 12)에서 **임베딩 전용 Ollama(`bge-m3`) + 생성 Amazon Bedrock + Neo4j Aura** 조합으로 FinGraph-Agent를 운영하는 절차를 정리한다.

- **운영 원칙**
  - **AWS 자격증명:** `.env`에 `AWS_ACCESS_KEY_ID`·`AWS_SECRET_ACCESS_KEY`를 넣지 않고 **EC2 IAM 역할**만 사용한다.
  - **LLM 및 임베딩:** 초안 생성 LLM은 `configs/app.yaml`의 `llm.provider: bedrock`만 사용한다. EC2의 Ollama 컨테이너는 실제 검색기(`VectorSearch(conn, OllamaEmbedder())`) 질의 임베딩을 위한 **`bge-m3`만** 내려받으며, 로컬 생성 모델(`qwen2.5:7b`)은 받지 않는다.
  - **지식그래프:** 외부 **Neo4j Aura Free** 인스턴스에 접속한다.
  - **과금·접근 보호:** `DEMO_ACCESS_CODE` 헤더 검증과 `configs/app.yaml`의 `demo.daily_cap: 20` 일일 상한을 운영에서도 그대로 유지한다.
  - **포트 정리:** 외부는 HTTP **`80`**(Streamlit `80:8501`)만 공개하고, `8501`·`8000`·`5432`는 외부에 열지 않는다.

---

## 1. EC2 생성 (IAM 역할 + IMDSv2 설정)

### 1-1. EC2용 IAM 역할 생성 (최소 권한)
AWS 콘솔 → **IAM > 역할(Roles) > 역할 만들기** → 신뢰할 수 있는 엔터티: **AWS 서비스 / EC2**.

아래 최소 권한 인라인 정책을 연결한다 (`<ACCOUNT_ID>`, `<S3_BACKUP_BUCKET>`은 본인 값으로 치환):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "BedrockInvoke",
      "Effect": "Allow",
      "Action": [
        "bedrock:InvokeModel",
        "bedrock:InvokeModelWithResponseStream"
      ],
      "Resource": "*"
    },
    {
      "Sid": "S3DraftsBackup",
      "Effect": "Allow",
      "Action": [
        "s3:PutObject",
        "s3:ListBucket"
      ],
      "Resource": [
        "arn:aws:s3:::<S3_BACKUP_BUCKET>",
        "arn:aws:s3:::<S3_BACKUP_BUCKET>/drafts/*"
      ]
    }
  ]
}
```

### 1-2. EC2 인스턴스 사양 및 필수 고급 설정
- **AMI:** Ubuntu Server 24.04 LTS (64-bit x86)
- **인스턴스 유형:** `t3.medium` (2 vCPU, 4 GiB RAM — PostgreSQL + `bge-m3` 전용 Ollama + FastAPI + Streamlit 운영 기준, 스왑 4GB 병행)
- **스토리지:** EBS `gp3` 20 GiB
- **키 페어:** SSH 접속용 `.pem` 생성 (로컬 보관, 저장소 커밋 금지)
- **고급 세부 정보 (필수):**
  - **IAM 인스턴스 프로파일:** 1-1에서 만든 EC2 IAM 역할 선택
  - **메타데이터 액세스 가능:** `활성화됨`
  - **메타데이터 버전:** `V2 전용(토큰 필수)`
  - **메타데이터 응답 홉 제한(Hop Limit):** **`2`** *(기본값 `1`이면 Docker 컨테이너 내부의 `boto3`가 IMDSv2 메타데이터에서 IAM 역할 자격증명을 받지 못해 실패한다)*

---

## 2. 보안그룹 (포트 정리)

EC2 보안그룹의 **인바운드 규칙**은 아래 2개만 연다. 아웃바운드는 기본 허용(Bedrock·Neo4j Aura·S3 HTTPS 호출 필요).

| 포트 / 프로토콜 | 소스 | 용도 | 외부 공개 여부 |
| :--- | :--- | :--- | :---: |
| `22` / TCP | **내 IP** (`/32`) | SSH 관리 접속 | 내 IP 한정 |
| `80` / TCP | `0.0.0.0/0` | Streamlit 화면 (`80:8501` 매핑) | 공개 |
| `8501` / TCP | — | Streamlit 컨테이너 내부 포트 | **열지 않음** |
| `8000` / TCP | — | FastAPI (`127.0.0.1:8000` 내부 바인딩) | **열지 않음** |
| `5432` / TCP | — | PostgreSQL (`127.0.0.1:5432` 내부 바인딩) | **열지 않음** |

---

## 3. 배포

### 3-1. 초기 설치 (EC2 SSH 접속 후 1회)
```bash
git clone <저장소-URL> /opt/fingraph-agent
cd /opt/fingraph-agent
bash deploy/ec2_bootstrap.sh
```
`deploy/ec2_bootstrap.sh`는 4GB 스왑파일, Docker Engine + Compose 플러그인, 공식 PGP 서명 검증을 거친 AWS CLI v2를 설치한다. `docker` 그룹 적용을 위해 SSH 세션을 한 번 끊고 다시 접속한다.

### 3-2. 운영 `.env` 작성 (비밀값 커밋 금지 · AWS 액세스 키 미기재)
```bash
cd /opt/fingraph-agent
cp deploy/env.prod.example .env
chmod 600 .env
nano .env
```
- `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `AWS_REGION`, `DEMO_ACCESS_CODE`, `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`, `S3_BACKUP_BUCKET`을 채운다.
- `AWS_ACCESS_KEY_ID`와 `AWS_SECRET_ACCESS_KEY`는 넣지 않는다.
- `configs/app.yaml`에 `llm.provider: bedrock`과 `demo.daily_cap: 20`이 유지되어 있는지 확인한다.

### 3-3. 컨테이너 기동 및 확인
기존 `docker-compose.yml`은 수정하지 않고 운영 override(`deploy/docker-compose.prod.yml`)를 겹쳐 실행한다.

```bash
cd /opt/fingraph-agent
docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml up -d --build
```

정상 기동 확인:
```bash
# 실행 중인 컨테이너 확인 (postgres, ollama(bge-m3 전용), api, ui 기동; ollama-pull은 bge-m3 수신 후 종료)
docker compose -f docker-compose.yml -f deploy/docker-compose.prod.yml ps

# FastAPI 헬스체크 (EC2 내부 127.0.0.1:8000)
curl -s http://127.0.0.1:8000/health
# 기대 응답: {"status":"ok","db":"ok","ollama":"ok","neo4j":"미설정"}
```
브라우저에서 `http://<EC2-퍼블릭-IP>`(포트 80, `:8501` 없음)로 접속해 화면이 열리는지 확인한다.

---

## 4. S3 초안 백업 (및 Neo4j Aura 유지)

1. AWS 콘솔 → **S3 > 버킷 만들기**에서 백업 버킷을 생성하고 **모든 퍼블릭 액세스 차단**을 유지한다.
2. `.env`의 `S3_BACKUP_BUCKET`에 버킷 이름을 입력한다.
3. 수동 백업 테스트 (IAM 역할 권한 검증):
   ```bash
   cd /opt/fingraph-agent
   bash deploy/backup_drafts_to_s3.sh
   ```
4. 일일 자동 백업 크론 등록 (`crontab -e`):
   ```cron
   # 매일 UTC 18:00 (KST 03:00) 초안·피드백·호출한도 테이블을 S3로 백업
   0 18 * * * /opt/fingraph-agent/deploy/backup_drafts_to_s3.sh >> /var/log/fingraph_backup.log 2>&1
   ```
   *(Neo4j Aura Free 정지 방지용 24시간 Heartbeat 크론도 필요 시 함께 등록한다.)*

---

## 5. AWS Budgets 알림 설정

1. AWS 콘솔 → **Billing and Cost Management > Budgets > 예산 생성**.
2. **비용 예산(Cost budget)** 선택 → 월별 예산(예: `$15` 또는 `$25`) 설정.
3. 알림 임계치 추가:
   - 실제 비용 `80%` 도달 시 이메일 알림
   - 예측 비용 `100%` 도달 시 이메일 알림
4. **주의:** AWS Budgets는 알림만 발송하며 요금을 자동으로 끊지 않는다. 실제 과금 상한은 애플리케이션의 `DEMO_ACCESS_CODE` 인증과 `configs/app.yaml`의 `demo.daily_cap: 20` (`call_quota` 테이블)이 차단한다.

---

## 6. 쓰지 않을 때 인스턴스 중지(Stop) 방법 및 예상 월 비용

### 6-1. 인스턴스 중지(Stop) · 재시작(Start) 방법
- **콘솔:** EC2 > 인스턴스 선택 > **인스턴스 상태 > 인스턴스 중지(Stop)** *(주의: **종료(Terminate)**를 누르면 인스턴스와 디스크가 삭제된다)*
- **AWS CLI (로컬 관리 PC에서 실행 시 참고 명령):**
  ```bash
  # 중지 (EC2 컴퓨팅·퍼블릭 IPv4 과금 중단, EBS 데이터 보존)
  aws ec2 stop-instances --instance-ids <INSTANCE_ID>

  # 필요할 때 다시 시작
  aws ec2 start-instances --instance-ids <INSTANCE_ID>
  ```
- **재시작 시 주의사항:**
  - `deploy/docker-compose.prod.yml`에 `restart: unless-stopped`가 설정되어 있어 인스턴스를 다시 켜면 `postgres`·`ollama`·`api`·`ui` 컨테이너가 자동으로 올라온다.
  - 탄력적 IP(EIP)를 쓰지 않으면 중지 후 재시작할 때마다 퍼블릭 IP가 바뀐다. 반대로 **EIP를 할당해 두고 인스턴스를 중지하면 미연결 EIP 요금(시간당 약 $0.005)이 계속 과금**되므로, 데모 용도라면 EIP 없이 동적 퍼블릭 IP를 쓰는 편이 저렴하다.

### 6-2. 예상 월 비용 (참고용 · 서울 리전 `ap-northeast-2` On-Demand 기준)

> 실제 요금은 리전·환율·AWS 요금 개정에 따라 달라질 수 있으므로 AWS Pricing Calculator에서 최종 확인한다.

| 항목 | 단가(참고) | 24시간 상시 가동 (730h/월) | 미사용 시 중지 (일 2h · 60h/월) | 비고 |
| :--- | :--- | ---: | ---: | :--- |
| EC2 `t3.medium` | 약 $0.052 / 시간 | 약 $38.0 | 약 $3.1 | 중지(Stop) 중에는 $0 |
| 퍼블릭 IPv4 | $0.005 / 시간 | 약 $3.7 | 약 $0.3 | EIP 미사용 기준, 중지 중 $0 |
| EBS `gp3` 20 GiB | 약 $0.091 / GiB·월 | 약 $1.8 | 약 $1.8 | 중지 중에도 스토리지 과금 유지 |
| S3 백업 (< 1 GiB) | 약 $0.025 / GiB·월 | < $0.1 | < $0.1 | 초안 SQL 덤프 소용량 |
| Neo4j Aura Free | 무료 티어 | $0.0 | $0.0 | 24시간 Heartbeat로 정지 방지 |
| Amazon Bedrock | 종량제 (`daily_cap: 20`) | 사용량 비례 | 사용량 비례 | 캐시 조회는 $0, 실시간 생성 시만 과금 |
| **예상 합계 (Bedrock 제외)** | | **약 $43.6 / 월** | **약 $5.3 / 월** | 시연 외 시간 중지 시 약 88% 절감 |
