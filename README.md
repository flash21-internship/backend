# 교수 채용 검색 서비스 · 백엔드

사용자가 채용 조건을 확인하면 백엔드가 지원서를 조회하고, 어떤 자료가 조건을 충족하는지 근거와 함께 저장합니다. **B는 대화와 결과 이력, C는 원천 데이터와 검색을 담당합니다.**

[개발 로드맵](ROADMAP.md) · [결정 사항과 남은 질문](docs/MILESTONES.md) · [첫 검색 시연](docs/FIRST_SEARCH.md) · [후속 검색 API](docs/M2_API.md)

## 지금 가능한 일

- **첫 검색** — 질문에서 조건을 추출하고 사용자가 수정·확정한 조건으로 검색합니다.
- **후속 검색** — 현재 보고 있는 결과에서 더 좁히거나 기본 후보군 전체를 다시 검색합니다. 이전 탭을 열면 당시의 조건과 근거도 복원합니다.
- **다음 단계** — 문서에서 조건을 찾고, 모호한 질문을 다시 확인하며, 긴 대화를 새 창에서 이어가는 기능은 M3에서 구현합니다.

## SQL 안전 규칙

- 읽기 전용 DB 계정으로 `SELECT` 한 문장만 실행하고, 실행 시간과 행 수를 제한합니다.
- 후속 검색은 선택한 후보군 안에서만 실행합니다. `public.professors`처럼 스키마를 직접 지정한 SQL은 거부합니다.
- 실제 지원자 데이터는 로그인과 권한 관리가 준비된 뒤에 넣습니다.

## 로컬 DB와 테스트

전역 파이썬에 설치된 버전과 섞이지 않게 레포 전용 가상환경을 씁니다.

```bash
python3.12 -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
```

PostgreSQL 18과 pgvector가 필요합니다. `.env.example`을 `.env`로 복사하고 `app` 계정과 DB를 만든 뒤, DB 관리자 계정으로 확장을 한 번 켭니다.

```bash
psql -d app -c "CREATE EXTENSION vector;"
```

가상 데이터는 빈 DB에 한 번 넣습니다.

```bash
psql -h localhost -U app -d app -1 -v ON_ERROR_STOP=1 -c "SET search_path TO public" -f db/schema.sql -f db/seed.sql
```

검색은 읽기 전용 계정으로 실행합니다. DB 관리자 계정으로 한 번 만들고 비밀번호를 정합니다.

```bash
psql -d app -f db/reader.sql
psql -d app -c "\\password search_reader"
```

가상 데이터로 검색하려면 `.env`의 `SOURCE_DB_*`를 `localhost`, `5432`, `app`, `search_reader`로 채우고 `SOURCE_DB_MAPPING`은 비워 둡니다.

- `db/expected.json`: 예시 질문의 조건 JSON과 정답 지원 번호, 근거 ID, 확인 불가 지원 번호
- `AUTH_TEST_POSTGRES=1 python -m pytest`: DB를 새로 만들 권한이 있는 계정으로 로그인부터 검색 결과까지 확인합니다. CI는 이 방식으로 실행합니다.
- `python -m pytest`: 임시 스키마에서 실행하고 되돌리므로 위에서 넣은 데이터는 바뀌지 않습니다.

## 회사 DB 접속

각자 PC에서 회사 DB에 직접 접속합니다. 접속 정보는 GitHub이 아닌 곳에서 전달받아 자신의 `.env`에 `SOURCE_DB_*`로 적습니다.

- 접속 정보, 실제 테이블명·컬럼명, 지원자 데이터는 **커밋, PR, 이슈에 적지 않습니다.**
- 실제 구조가 필요한 파일은 Git에서 제외되는 `private/`에 둡니다.
- 검색 코드는 `applicants`, `achievements`처럼 우리가 정한 이름만 씁니다. 회사 DB를 조회할 때는 `SOURCE_DB_MAPPING=private/source_mapping.sql`로 매핑 파일을 지정합니다. 매핑 파일은 GitHub이 아닌 곳에서 전달받습니다.
- 앱은 회사 DB에 읽기 전용으로 접속합니다. 연결은 다음 명령으로 확인합니다.

```bash
python -c "from dotenv import load_dotenv; load_dotenv(); from app import source_db; source_db.connect().close(); print('연결됨')"
```

## 프로젝트 개요

채용 조건을 대화로 입력하거나 문서로 업로드하면, 조건에 맞는 교수를 찾아 근거와 함께 보여주는 채팅 서비스입니다.
AI는 조건 검색만 돕고, 채용과 탈락은 사람이 결정합니다.

[API 명세](docs/API.md) · [대화와 메시지](docs/CONVERSATIONS.md) · [검색 범위와 이력](docs/M2_API.md)

질문을 해석하는 방법과 지원서를 조회하는 방법은 따로 설정합니다.

| 설정 | 기본 동작 | 실제 서비스와 연결할 때 |
|---|---|---|
| `FIRST_SEARCH_EXTRACTOR` | 등록된 예문을 `MockAI`가 해석합니다. | `ai`로 설정하고 `AI_URL`에 AI 서버 주소를 지정합니다. |
| `FIRST_SEARCH_BACKEND` | `mock`으로 가상 정답을 반환합니다. | `database`로 설정하고 읽기 전용 원천 DB를 연결합니다. |

전체 서비스 실행 방법은 `devOps` 저장소의 README를 참고하세요.

## 전체 구조

아래 그림과 기술 목록은 M3에서 연결할 문서 처리와 벡터 검색까지 포함합니다.

```text
frontend → backend → AI (Ollama, KURE-v3, Docling)
              ↓
     PostgreSQL + pgvector
```

- DB에는 `backend`만 접근합니다.
- 현재 검색에서는 AI가 질문을 구조화된 조건으로 바꿉니다. 백엔드는 사용자가 확정한 조건으로 SQL을 만들고 검사한 뒤 실행합니다.

## 기술 스택

| 기술 | 역할 | 레포 |
|---|---|---|
| React | 채팅 화면 | `frontend` |
| FastAPI | API 서버 | `backend`, `AI` |
| PostgreSQL | 교수, 논문, 조건, 대화, 검색 결과 저장 | `backend` |
| pgvector | 벡터 저장, 유사도 검색 | `backend` |
| sqlglot | 생성된 SQL 검사 | `backend` |
| Ollama + `qwen3:8b` | 질문 분류, 조건 추출, text-to-SQL, 답변, 요약 | `AI` |
| [KURE-v3](https://huggingface.co/nlpai-lab/KURE-v3) | 임베딩 (1,024차원) | `AI` |
| Docling | 업로드 문서의 표와 본문 추출 | `AI` |

Elasticsearch는 사용하지 않습니다. vLLM과 파인튜닝은 필요할 때 검토합니다.

## 핵심 동작

첫 검색에 성공하면 조건을 충족한 지원서가 **기본 후보군**이 됩니다. 추가 조건으로 목록을 좁혀도 기본 후보군은 유지됩니다. 기본 조건을 교체할 때는 사용자가 변경을 확인하고 검색에 성공해야 새 후보군이 생깁니다.

M3에서는 업로드한 공고문의 원문을 조건과 연결하고, 대화가 길어지면 요약과 검색 이력을 새 대화로 넘길 계획입니다. 개인에 관한 사실은 DB 근거가 있는 경우에만 표시합니다.

## 역할 분담

| 담당 | 레포 | 맡을 일 |
|---|---|---|
| A. 프론트엔드 | `frontend` | 채팅 화면, 조건 카드, 결과 표, 파일 업로드, 새 창 이어가기 |
| B. 백엔드: 대화 | `backend` | 대화·메시지 API, 후보군과 검색 결과 저장, 컨텍스트 한도, 로그인, 일정·레포 간 조율 |
| C. 백엔드: 데이터·검색 | `backend` | DB 스키마, 교수·논문 데이터, 조건별 SQL 조립, SQL 검사·실행, 평가용 정답 SQL과 채점 |
| D. AI: LLM | `AI` | 질문 분류, 조건 추출, text-to-SQL, 일반 답변, 대화 요약 |
| E. AI: 문서·임베딩 | `AI` | Docling 표 추출, KURE-v3 임베딩, 문서 검색, 연구 분야 유사 검색 |

## 진행 순서

[로드맵](ROADMAP.md)에서 첫 검색과 후속 검색의 검증 기록, M3의 담당별 작업을 확인할 수 있습니다. 새 기능은 가상 데이터로 먼저 확인하고 실제 API와 연결해 결과와 근거를 대조합니다.

API나 조건 JSON 형식을 바꾸는 PR은 관련 담당자가 모두 확인합니다.

## B-02 PostgreSQL 인증

[마일스톤별 협의 안건](docs/MILESTONES.md)에서 B·C의 DB 운영 범위와 통합 기준을 확인합니다.

기본값은 `AUTH_BACKEND=postgres`입니다. 기존 libpq 환경 변수 `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `PGPASSWORD`를 사용합니다. 개발용 DB를 지정하고 가상 계정만 생성하세요. 계정은 자동 발급되지 않습니다.

```bash
python -m pip install -r requirements-dev.txt
python -m app.auth_admin migrate
python -m app.auth_admin create-user demo "테스트 사용자"
export AUTH_ORIGIN=http://localhost:8000
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- 마이그레이션은 관리자가 별도로 실행합니다. [001_auth.sql](app/migrations/001_auth.sql), [002_conversations.sql](app/migrations/002_conversations.sql), [003_first_search.sql](app/migrations/003_first_search.sql), [004_result_source.sql](app/migrations/004_result_source.sql), [005_result_history.sql](app/migrations/005_result_history.sql)은 PostgreSQL 14 이상에서 `app` 스키마에만 적용하며 다시 실행해도 계정을 덮어쓰지 않습니다. 기존 동명 객체가 있는 DB는 구조를 먼저 확인하세요.
- 계정 생성 명령은 비밀번호를 두 번 입력받고 Argon2id 해시만 저장합니다. 동일 사용자명으로 다시 생성할 수 없습니다. 비밀번호 변경 또는 계정 비활성화 시 DB 트리거가 기존 세션을 폐기합니다.
- API는 시작 시 DDL을 실행하지 않습니다. 인증 DB가 준비되지 않았거나 연결할 수 없으면 인증 요청에 503을 반환하며 메모리로 자동 전환하지 않습니다.
- `AUTH_TEST_POSTGRES=1 python -m pytest`는 테스트별 임시 DB를 생성한 뒤 삭제합니다. 전용 테스트 클러스터에서만 CREATEDB 권한으로 실행합니다. 일반 `python -m pytest`는 DB 통합 테스트를 건너뜁니다.

### DB 없이 개발하기

명시적으로 메모리 모드를 선택한 경우에만 `AUTH_USERS_JSON`을 사용합니다. 이 모드에서는 서버 재시작 시 세션과 로그인 제한이 초기화됩니다.

```bash
export AUTH_BACKEND=memory
export AUTH_ORIGIN=http://localhost:8000
export AUTH_USERS_JSON="$(python -c '
import getpass, json
from argon2 import PasswordHasher
password = getpass.getpass("개발용 비밀번호: ")
if not password:
    raise SystemExit("비밀번호가 필요합니다.")
print(json.dumps([dict(user_id="u1", username="demo", display_name="Demo",
                       password_hash=PasswordHasher().hash(password))]))
')"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

1. [Swagger UI](http://localhost:8000/api/docs)에서 `POST /api/auth/login`에 username 값 `demo`와 설정한 password를 보냅니다.
2. 같은 브라우저에서 `GET /api/auth/me`로 사용자와 `csrf_token`을 확인합니다.
3. `POST /api/auth/logout`의 `X-CSRF-Token`에 해당 값을 입력합니다. 성공하면 204, 이후 사용자 조회는 401입니다.

통합 환경의 기본 `AUTH_ORIGIN`은 `http://localhost:3000`입니다. 실제 브라우저 출처와 포트까지 일치시킵니다.
로그인에는 Origin이 필요하고, 로그인 후 변경 요청에는 Origin과 CSRF 헤더가 모두 필요합니다.
HTTPS 출처에서는 Secure 쿠키를 사용합니다.

### 후속 API 연결

보호할 라우터에서 `CurrentSession`으로 사용자를 확인합니다. 조회 시 세션의 user_id로 범위를 제한하고,
`require_owner`에 저장된 소유자 ID와 실제 상위 대화 ID, 경로의 대화 ID를 전달합니다.
현재 대화·메시지·결과는 세션 사용자의 소유 범위로 제한합니다. 문서 조회는 M3에서 연결할 예정입니다.

### 개발 환경의 인증 제한

- 세션은 마지막 인증 요청 후 30분 또는 최초 로그인 후 8시간 중 먼저 도달한 시점에 만료됩니다. 계정당 최대 5개를 유지하며 초과 시 가장 오래된 세션을 폐기합니다.
- 최근 60초의 실패 및 처리 중인 로그인 요청을 사용자명당 5건, 요청 출발지당 30건, 저장소 전체 120건으로 제한합니다. 성공한 요청은 집계에서 뺍니다. 비밀번호 검증은 프로세스별로 동시에 최대 2건을 처리합니다.
- 제한에 도달하면 HTTP 429와 `LOGIN_LIMITED`를 반환합니다. 클라이언트는 `Retry-After`에 표시된 초만큼 기다린 후 다시 시도합니다.
- 출발지는 ASGI의 `request.client.host`입니다. 프록시가 있으면 신뢰할 프록시와 실제 클라이언트 주소 전달 설정을 배포 전에 확인합니다. 모든 요청이 한 주소로 전달되면 여러 사용자가 출발지 제한을 공유합니다.

PostgreSQL 모드에서는 세션과 로그인 제한이 여러 서버 인스턴스 간에 공유됩니다. 만료된 세션은 조회에서 즉시 제외하고 다음 로그인 성공 시 정리합니다. 실데이터 사용 전 실제 대화·문서·결과의 소유권 검증을 완료해야 합니다.

## B-02~B-04 코드 위치

| 작업 | 소스 | 테스트 |
|---|---|---|
| 앱 생성과 관리자 명령 | `app/main.py`, `app/auth_admin.py` | `tests/api/` |
| HTTP 라우터, 요청 의존성, 오류 변환 | `app/api/routers/`, `app/api/dependencies/`, `app/api/handlers.py` | `tests/api/` 및 기능별 API 테스트 |
| B-02 인증과 세션 | `app/auth/` | `tests/auth/` |
| B-03 대화와 메시지 | `app/conversations/` | `tests/conversations/` |
| B-04 조건과 첫 검색 | `app/first_search/` | `tests/first_search/` |
| PostgreSQL 연결과 마이그레이션 실행 | `app/db/`, `app/migrations/*.sql` | `tests/conftest.py`, `tests/integration/` |

라우터 간에는 직접 가져오기를 피하고 공통 요청 검사는 `app/api/dependencies/`에 둡니다.
검색 조건과 응답 계약은 `first_search/contracts.py`, 상태 변경은 `service.py`,
저장 쿼리는 `repository.py`, 모의 응답은 `mocks.py`에서 관리합니다.
검색 서비스는 `providers.py`에서 [`FIRST_SEARCH_BACKEND`](docs/FIRST_SEARCH.md#검색-서비스-선택)로 선택합니다. 기본값은 `mock`입니다.
새 SQL은 `app/db/migrations.py`에 적용 순서대로 등록합니다.

## ARTEX 보안 미들웨어 설정 (`ARTEX_*`)

`app/security/`는 `ArtexGuardMiddleware`로 미끼 경로·경로 탐색·WAF 우회·스머글링·404 폭주·SSE 동시 연결을 방어합니다. 모든 환경 변수는 선택이며 기본값으로 동작합니다.

| 환경 변수 | 기본값 | 설명 |
|---|---|---|
| `ARTEX_TRUST_PROXY` | `0` | 리버스 프록시(Nginx 등) 뒤 운영 시 반드시 `1`로 설정. `0`인 상태에서 `X-Forwarded-For`가 수신되면 경고 로그를 남기고 TCP peer IP를 사용합니다. |
| `ARTEX_TRUSTED_PROXY_HOPS` | `1` | `ARTEX_TRUST_PROXY=1`일 때 `X-Forwarded-For` 오른쪽에서 신뢰할 프록시 홉 수 (Nginx 단독 `1`, Cloudflare+Nginx `2`). |
| `ARTEX_ALLOWED_HOSTS` | *(미설정)* | 허용할 `Host` 헤더 쉼표 구분 목록 (운영 시 설정 권장, 불일치 시 `421`). |
| `ARTEX_BAN_RETRY_AFTER_SEC` | `3600` | IP 자동 차단 TTL(초) 및 `Retry-After` 응답 값. TTL 만료 시 자동 해제됩니다. |
| `ARTEX_PROBE_WINDOW_SEC` | `30.0` | 404/프로브 폭주 집계 슬라이딩 윈도우(초). |
| `ARTEX_PROBE_BURST_LIMIT` | `15` | 윈도우 내 404/프로브 임계치 초과 시 IP 자동 차단. |
| `ARTEX_API_RATE_WINDOW_SEC` | `60.0` | `/api/*` 레이트 리밋 윈도우(초). |
| `ARTEX_API_RATE_LIMIT` | `120` | 윈도우 내 IP당 `/api/*` 허용 요청 수. |
| `ARTEX_MAX_DISTINCT_UAS_PER_IP` | `0` | IP당 서로 다른 User-Agent 순환 제한(`0`이면 비활성, 양수 설정 시 초과 요청을 `429`로 스로틀링). |
| `ARTEX_UA_WINDOW_SEC` | `300.0` | User-Agent 순환 집계 윈도우(초). |
| `ARTEX_UA_ROTATION_BAN` | `0` | `1`일 때만 UA 순환 초과 시 IP 차단(기본 `0`: 공유 NAT 오탐 방지를 위해 `429` 스로틀링만 적용). |
| `ARTEX_MAX_SSE_PER_IP` | `10` | `/events`, `/api/events` IP당 최대 동시 스트림 수(초과 시 `503`). |
| `ARTEX_BLOCK_HPP` | `1` | 중복 쿼리 파라미터 키(HPP) 차단(`400`). |
| `ARTEX_EXEMPT_LOOPBACK` | `1` | 루프백(`127.0.0.1`, `::1`) 예외 처리 여부. |
| `ARTEX_MAX_BODY_BYTES` | `65536` | 일반 요청 최대 바디 크기(바이트, 청크 전송 포함 `413`). |
| `ARTEX_UPLOAD_MAX_BODY_BYTES` | `20971520` | `/api/documents` 업로드 경로 최대 바디 크기(20MB). |
| `ARTEX_GUARD_DB_PATH` | *(미설정)* | 차단 IP·감사 로그를 영속 저장할 쓰기 가능한 SQLite 경로(미설정 시 메모리 전용). |
| `ARTEX_DISABLE_DOCS` | `0` | `1` 설정 시 `/api/docs` 및 `/api/openapi.json` 비활성화(운영 권장). |

> **프록시 배포 주의**: `frontend`(Nginx) → `backend`(FastAPI) 구성에서 `ARTEX_TRUST_PROXY=0`으로 두면, Nginx가 루프백일 때 가드가 모든 실사용자를 예외 처리하거나 Docker 브리지 IP 하나로 묶어 전체 사용자가 로그인·요청 제한을 공유하게 됩니다. 프록시 뒤에서는 `ARTEX_TRUST_PROXY=1`과 `ARTEX_TRUSTED_PROXY_HOPS`를 반드시 설정하세요.
