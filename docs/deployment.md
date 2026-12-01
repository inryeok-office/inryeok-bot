# 배포 가이드

GSMSV 운영 worker/executor의 부팅 순서, backup, 안전한 복구 및 rollback은
`docs/worker-recovery.md`를 먼저 확인합니다. 아래 일반 Compose 명령은
운영의 미분류 대기 Job을 보호하는 절차를 대신하지 않습니다.
GPT-6 후보 검증과 전역 모델 변경은 `docs/gpt6-migration.md`를 따릅니다.

운영 도메인은 배포 시 결정하며 코드나 저장소에 고정하지 않습니다.
production의 `PUBLIC_BASE_URL`에는 HTTPS origin이 필요합니다.

```bash
docker compose build
docker compose run --rm worker codex login
docker compose up -d postgres
docker compose run --rm web alembic upgrade head
docker compose up -d
```

web과 worker는 동일한 non-root 이미지를 사용합니다. GSMSV 운영에서는
Codex 실행기가 별도 systemd 서비스이며 worker는 제한된 Unix socket으로만
연결합니다. Codex 인증 파일은 전용 실행기 계정의 비공개 디렉터리에 두고
파일 내용을 출력하거나 이미지에 복사하지 마십시오. Caddy는 예전 hosting
환경의 fallback이며 GSMSV 공개 ingress는 호스트 Nginx가 담당합니다.
