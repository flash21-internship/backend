# backend

교수 채용 검색 채팅 서비스의 API 서버입니다. **담당: B(대화), C(데이터·검색)**

## 이 레포에서 하는 일

- 대화, 메시지, 조건, 후보군, 검색 결과 저장
- 조건별 SQL 조립, AI가 만든 SQL의 검사와 실행
- 컨텍스트 한도 확인과 새 대화로 이어가기
- 로그인과 권한 관리

## SQL 안전 규칙

- 읽기 전용 DB 계정으로 `SELECT` 한 문장만 실행하고, 실행 시간과 행 수를 제한합니다.
- 후속 검색은 서버가 기본 후보군 안으로 제한합니다. `public.professors`처럼 스키마를 직접 지정한 SQL은 거부합니다.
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
psql -h localhost -U app -d app -1 -v ON_ERROR_STOP=1 -f db/schema.sql -f db/seed.sql
```

- `db/expected.json`: 예시 질문의 조건 JSON과 정답 지원 번호, 근거 ID, 확인 불가 지원 번호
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

> 현재는 서비스 연결 상태만 확인하는 기본 골격입니다. 전체 실행 방법은 `devOps` 레포의 README를 참고하세요.

## 전체 구조

```text
frontend → backend → AI (Ollama, KURE-v3, Docling)
              ↓
     PostgreSQL + pgvector
```

- DB에는 `backend`만 접근합니다.
- `AI`는 조건 JSON, SQL 문자열, 벡터, 답변을 돌려주고, SQL 검사·실행·저장은 `backend`가 합니다.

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

1. 대화나 문서에서 채용 조건을 추출하고, 사용자가 조건 카드에서 확인·수정합니다.
2. 필수 조건을 만족하는 교수를 **기본 후보군**으로 고정합니다.
3. 이후 검색은 기본 후보군 안에서만 진행하고, 결과를 `R1`, `R2`처럼 저장합니다.
4. 필수 조건을 바꾸면 사용자 확인 후 후보군을 다시 만듭니다.
5. 일반 질문에도 답하되, 교수 개인에 대한 사실은 DB에 있는 내용만 답합니다.
6. 한 대화창에서는 맥락을 유지합니다. 컨텍스트 한도에 가까워지면 입력을 막고, 대화를 요약해 새 창에서 이어갑니다.

## 역할 분담 (5명)

| 담당 | 레포 | 맡을 일 |
|---|---|---|
| A. 프론트엔드 | `frontend` | 채팅 화면, 조건 카드, 결과 표, 파일 업로드, 새 창 이어가기 |
| B. 백엔드: 대화 | `backend` | 대화·메시지 API, 후보군과 검색 결과 저장, 컨텍스트 한도, 로그인, 일정·레포 간 조율 |
| C. 백엔드: 데이터·검색 | `backend` | DB 스키마, 교수·논문 데이터, 조건별 SQL 조립, SQL 검사·실행, 평가용 정답 SQL과 채점 |
| D. AI: LLM | `AI` | 질문 분류, 조건 추출, text-to-SQL, 일반 답변, 대화 요약 |
| E. AI: 문서·임베딩 | `AI` | Docling 표 추출, KURE-v3 임베딩, 문서 검색, 연구 분야 유사 검색 |

## 진행 순서

1. DB 스키마, 조건 JSON, API 요청·응답 형식을 함께 정합니다.
2. 가짜 응답과 가상 데이터로 레포별 개발을 시작합니다.
3. "질문 → SQL → 결과 표"를 전체 레포에 먼저 연결합니다.
4. 문서 업로드, 후속 검색, 새 창 이어가기를 추가합니다.
5. 평가하고 시연을 준비합니다.

API나 조건 JSON 형식을 바꾸는 PR은 관련 담당자가 모두 확인합니다.
