# 교수 채용 검색 서비스 API 명세서

이 문서는 [M1 당시의 API 16개](https://github.com/flash21-internship/backend/tree/e7499f4)를 기준으로 로그인부터 첫 검색까지 설명합니다. 현재 버전에서는 [후속 검색과 이력](M2_API.md)도 지원합니다. 실행 전 앱 DB에 마이그레이션 005까지 적용하세요.

예문은 `MockAI`로 재현할 수 있습니다. 자연어 질문을 사용하려면 `FIRST_SEARCH_EXTRACTOR=ai`와 `AI_URL`을 설정합니다. 실제 DB 조회는 `FIRST_SEARCH_BACKEND=database`로 따로 선택합니다. 문서 업로드는 M3 계획에 포함됩니다.

[실행 방법](../README.md) · [로드맵](../ROADMAP.md) · [협의 안건](MILESTONES.md) · 최신 필드와 응답은 문서 공개가 활성화된 서버의 `/api/openapi.json`과 `/api/docs`에서 확인하세요.

> [#25](https://github.com/flash21-internship/backend/pull/25)에서 검색 조건과 확인 불가 응답이 확장됐다. 아래 예시는 모의 검색 기준이다. 해당 버전에서 실패한 DB 검색 테스트는 [#27](https://github.com/flash21-internship/backend/pull/27)에서 해결하고 [재검증](../ROADMAP.md#m1-후속-검증)했다.

## 1. 공통 규칙

- 요청 본문은 JSON이다. 모든 경로에 `/api`가 포함돼 있다. `204`에는 본문이 없다. 요청 추적에는 응답 헤더 `X-Request-ID`를 사용한다.
- 대화와 검색은 PostgreSQL 인증과 [마이그레이션](../app/migrations) 004까지 필요하다. 메모리 인증으로는 영속 대화에 접근할 수 없다.
- 브라우저에서 쿠키를 유지한다. `Origin`은 서버의 `AUTH_ORIGIN`과 포트까지 일치해야 한다. 로그인과 세션 조회에서 받은 `csrf_token`을 변경 요청의 `X-CSRF-Token`에 넣는다.
- 로그인 쿠키 `session`은 `HttpOnly`, `SameSite=Lax`, 경로 `/api`이며 HTTPS 출처에서는 `Secure`가 적용된다. 유휴 만료는 30분, 세션 수명은 8시간이다.

| 요청 | 세션 쿠키 | Origin | X-CSRF-Token | Idempotency-Key |
|---|---|---|---|---|
| 상태 조회 | 불필요 | 불필요 | 불필요 | 불필요 |
| 로그인 | 불필요 | 필수 | 불필요 | 불필요 |
| 세션·대화·검색 결과 조회 | 필수 | 불필요 | 불필요 | 불필요 |
| 로그아웃 | 필수 | 필수 | 필수 | 불필요 |
| 대화 경로 아래 모든 POST·PATCH 및 대화 생성 | 필수 | 필수 | 필수 | 필수 |

작업마다 공백 없는 출력 가능 ASCII 1~128자로 새 요청 키를 만든다. 응답을 받지 못했거나 재시도 가능한 오류가 발생하면 **같은 작업에 같은 키와 본문**을 다시 보낸다. 같은 사용자와 경로에서 저장된 키에 다른 입력을 보내면 `409 IDEMPOTENCY_CONFLICT`가 발생한다.

## 2. 엔드포인트

### 상태와 인증

| 메서드 | 경로 | 요청 | 성공 | 응답 |
|---|---|---|---|---|
| GET | `/api/health` | 없음 | 200 | `{"status":"ok"}` |
| GET | `/api/status` | 없음 | 200 | `{"db":true,"ai":false}` 등 연결 여부 |
| POST | `/api/auth/login` | `username` 1~128자, `password` 1~1,024자 | 200 | 세션 쿠키와 `user_id`, `display_name`, `csrf_token` |
| GET | `/api/auth/me` | 없음 | 200 | 로그인과 같은 사용자 정보 및 CSRF 토큰 |
| POST | `/api/auth/logout` | 본문 없음 | 204 | 세션 폐기 및 쿠키 제거 |

`status`는 기본 PostgreSQL 연결과 AI 서비스의 `/health`를 각각 확인한다. HTTP 200이어도 개별 값은 false일 수 있다. 검색 전용 DB 연결과 실제 조건 추출 성공 여부는 별도로 확인한다.

### 대화와 메시지

| 메서드 | 경로 | 요청 | 성공 | 응답 |
|---|---|---|---|---|
| POST | `/api/conversations` | `{}` 또는 `{"title":"교수 검색"}` | 201 | 생성한 대화 |
| GET | `/api/conversations` | 쿼리 `limit`, `cursor` | 200 | 본인 대화 목록, 최신순 |
| GET | `/api/conversations/{cid}` | 없음 | 200 | 대화와 현재 버전, 활성 결과 ID |
| POST | `/api/conversations/{cid}/messages` | `content`, 선택 사항 `as_of` | 201 | 저장한 메시지와 선택적 검색 초안 |
| GET | `/api/conversations/{cid}/messages` | 쿼리 `limit`, `cursor` | 200 | 메시지 목록, 작성순 |

- `cid`는 생성 응답의 `conversation_id`(UUID)다. 제목은 1~200자이며 생략하면 “새 대화”다. 대화에는 `title`, `created_at`, `criteria_version`, `candidate_version`, `active_result_id`, `input_locked`가 포함된다.
- 본문은 공백만으로 작성할 수 없으며 최대 16,000자다. `as_of`는 YYYY-MM-DD이며 생략하면 저장 시점의 한국 날짜를 사용한다.
- 저장 응답은 `user_message_id`, `content`, `as_of`, `created_at`을 반환한다. 검색 질문이면 `intent="search"`, `assistant_message_id`, `assistant_content`, `draft`도 반환한다. `assistant_content`는 채팅에 보여 줄 답이며 조건으로 옮기지 못한 말과 이유가 들어간다. 조건을 하나도 찾지 못하면 `draft` 없이 답만 반환할 수 있다. 일반 메시지는 새 조건 카드를 만들지 않는다. 이력에서는 `message_id`와 `role`(user 또는 assistant)을 사용한다.

### 조건과 검색

| 메서드 | 경로 | 요청 | 성공 | 응답 |
|---|---|---|---|---|
| GET | `/api/conversations/{cid}/criteria` | 없음 | 200 | `draft`, `confirmed` 각각 없으면 null |
| PATCH | `/api/conversations/{cid}/criteria` | 초안 ID·수정 번호와 변경할 값 | 200 | 수정 번호가 증가한 초안 |
| POST | `/api/conversations/{cid}/criteria/cancel` | `draft_id`, `revision` | 204 | 미확정 초안만 폐기 |
| POST | `/api/conversations/{cid}/criteria/confirm` | `draft_id`, `revision` | 200 | `criteria_version`, `candidate_version`, `search_required` |
| POST | `/api/conversations/{cid}/search` | `criteria_version`, `scope`, 선택 사항 `limit` | 201 | 저장된 결과의 첫 페이지 |
| GET | `/api/conversations/{cid}/results/{rid}` | 쿼리 `limit`, `cursor` | 200 | 저장된 결과의 지정 페이지 |

`rid`는 검색 응답의 `result_id`(UUID)다. `R1` 같은 `label`은 표시용이다. 모든 목록과 결과에서 `limit`은 1~100, 기본 20이다. 첫 요청에는 커서를 생략하고 응답의 `next_cursor`가 null이면 종료한다. 다음 요청에는 같은 목록의 값을 URL 인코딩해 `cursor`로 전달한다. 대화·메시지 커서는 UUID이며 결과 커서는 서버가 발급한 문자열이다.

## 3. 첫 검색 예시

로그인하고 새 대화를 만든 뒤 아래 순서로 호출한다. 예시 UUID와 버전은 각 응답에서 받은 값으로 바꾼다. [시연 데이터와 실행 설정](FIRST_SEARCH.md)을 참고한다.

### ① 메시지 전송

`POST /api/conversations/{cid}/messages`

```json
{"content":"최근 2년 내 SCIE 등재 학술지에 1저자로 논문을 게재한 지원자","as_of":"2026-12-31"}
```

응답의 `draft`에 기준일, 필수 그룹 `required`, 우대 목록 `preferred`, `draft_id`, `revision`, 판정할 수 없는 조건 목록 `unverifiable`이 들어 있다. 새 검색 질문은 미확정 초안을 교체한다.

### ② 최소 편수를 2편으로 수정

`PATCH /api/conversations/{cid}/criteria`

```json
{
  "draft_id": "c51d6874-4f58-4b49-bd8f-86e22bec5dee",
  "revision": 1,
  "required": {
    "op": "and",
    "items": [
      {"id":"k1","field":"scie_first_author_count","operator":"gte","value":2,"years":2}
    ]
  }
}
```

`as_of`, `required`, `preferred` 중 하나 이상을 보낸다. null은 허용하지 않는다. 생략한 필드는 유지하고 전달한 그룹과 배열은 통째로 교체한다. 우대를 지우려면 `"preferred":[]`를 보낸다.

### ③ 최신 초안 확정

`POST /api/conversations/{cid}/criteria/confirm`

```json
{"draft_id":"c51d6874-4f58-4b49-bd8f-86e22bec5dee","revision":2}
```

첫 확정 응답 예시는 `{"criteria_version":1,"candidate_version":null,"search_required":true}`다. 확정만으로 검색이 실행되지는 않는다. 수정하지 않았다면 최초 초안의 번호를 쓴다. 취소할 때도 최신 초안 ID와 수정 번호를 보낸다.

### ④ 처음 검색하고 결과 저장

`POST /api/conversations/{cid}/search`

```json
{"criteria_version":1,"scope":{"type":"initial"},"limit":10}
```

M1에서 지원하는 범위는 `initial`뿐이다. 아래는 기본 `mock` 모드의 가상 응답이다.

```json
{
  "result_id":"ab80629c-eb98-4202-bb6c-62bf46919c30",
  "label":"R1",
  "source":"mock",
  "criteria_version":1,
  "candidate_version":1,
  "base_result_id":null,
  "total":1,
  "items":[{
    "application_id":"A03",
    "research_field":null,
    "evidence":[
      {"id":"J03","type":"paper","title":"가상 학술지 논문 3","criterion_id":"k1"},
      {"id":"J04","type":"paper","title":"가상 학술지 논문 4","criterion_id":"k1"}
    ],
    "matched_preferred":[]
  }],
  "unverifiable":[],
  "unverifiable_total":0,
  "next_cursor":null
}
```

- `source`는 서버 시작 시 선택한 검색 엔진이다. `FIRST_SEARCH_BACKEND=database`면 PostgreSQL을 조회하며 실패해도 모의 결과로 대체하지 않는다. 가상 DB도 `database`로 표시된다.
- 동일한 최신 확정 버전으로 다시 검색하면 저장한 결과를 사용한다. 검색 엔진을 바꿔 새로 조회하려면 새 조건 버전을 확정한다. 화면을 복원할 때는 `active_result_id`가 있으면 해당 결과를 GET으로 조회한다.
- 한 행은 지원서 한 건이다. `application_id`는 앞자리 0을 유지하는 문자열이다. `evidence[].type`은 `profile`, `paper`, `degree`, `career` 중 하나다. `criterion_id`는 조건 ID를 가리키며 `matched_preferred`는 충족한 우대 조건 ID 목록이다.

## 4. 조건과 확인 불가 처리

| field | operator | value 예시 | years |
|---|---|---|---|
| `field_group` | eq | `{"group":"이공","answers":{}}` | 생략 |
| `paper_count` | gte | `{"min_count":2,"authors":["1저자"],"indexes":["SCIE"]}` | 선택 |
| `research_field` | eq | `"로봇"` | 생략 |
| `degree` | eq | `{"level":"박사","major":"컴퓨터공학"}` | 생략 |
| `career` | gte | `{"workplace":"산업체","min_years":5}` | 생략 |
| `scie_first_author_count` | gte | `2` | 필수 |
| `top_first_author_count` | gte | `1` | 필수 |
| `sci_paper_count` | gte | `1` | 생략, SCI 인정 기준 미정 |

- `required`는 `op`가 `and` 또는 `or`인 그룹이다. `items`에 조건이나 하위 그룹을 1~20개 넣으며 최대 깊이는 4다. `preferred`는 개별 조건 최대 20개다. 전체 조건은 최대 40개이며 각 `id`는 영문·숫자·밑줄·하이픈 1~64자로 중복 없이 지정한다.
- 기존 숫자형 논문 편수는 정수 0~100,000, `years`와 `min_years`는 정수 1~100이다. SCIE 1저자는 공동1저자를 포함한다. 학회명 기준과 SCIE 등재 기준은 별개다.
- **확정 단계**에서 필수 AND는 모든 갈래를, OR는 한 갈래 이상을 판정할 수 있어야 한다. SCI만 필수이면 `422 UNVERIFIABLE_REQUIRED`가 발생한다.
- **검색 단계**에서 `total`은 필수 충족 지원서 수다. 충족 0건도 정상 응답이다. 자료 부족 사유는 `unverifiable`의 `criterion_id`, `reason`, 선택적 `application_id`로 전달한다. `unverifiable_total`은 공통 안내를 제외하고 지원서별로 한 번만 센다. 우대 조건만 미확인인 지원서는 충족 목록에도 있을 수 있다. 매 페이지에 전체 사유가 오므로 화면에서 누적하지 않는다.

### 확장 조건과 재질문 필드

아래는 [조건 모델](../app/first_search/contracts.py)이 허용하는 입력과 응답이다. 채팅으로 조건을 누적하고 재질문하는 흐름은 아직 연동되지 않았다. 사용자의 답을 전달하려면 편집 가능한 초안에 해당 조건을 포함해 수정하고 확정해야 한다.

- `paper_count.value`의 `min_count`는 1~1,000이다. `authors`는 1저자·교신저자·공동저자, `indexes`는 SCIE·SSCI·A&HCI·SCOPUS·KCI를 받는다. `accepted`에는 모집 분야 목록 `fields`, 원래 분류 `index`, 인정 분류 `counts_as`를 갖는 규칙을 최대 10개까지 넣는다. 세 배열의 기본값은 빈 배열이다.
- `unverifiable[].ask_group_of`에 모집 분야가 있으면 `field_group.value.answers`에 분야명별 계열을 넣는다. `group`과 답변의 허용값은 인문·이공이다.
- `ask_ongoing`은 종료일이 없는 경력의 재직 여부 확인을 뜻한다. `career.value.ongoing`은 기본 false이며 true는 기준일까지 재직으로 보는 선택이다.
- `records`는 확인이 필요한 기록의 `id`와 `title` 목록이다. 조건별 `decisions`는 판정 불가 지원서의 ID를 키로, 충족 여부를 불리언으로 받는다. 최대 5,000개이며 이미 판정된 결과에는 적용하지 않는다.

## 5. 오류와 복구

```json
{
  "error":{"code":"STALE_VERSION","message":"현재 조건을 다시 확인해 주세요.","retryable":false},
  "request_id":"b6fbef8e-6b82-4325-9634-65cd89ce2b10"
}
```

| HTTP | error.code | 클라이언트 처리 |
|---|---|---|
| 401 | `UNAUTHENTICATED` | 로그인 정보 또는 세션을 확인한다. |
| 403 | `FORBIDDEN` | 출처와 CSRF 토큰을 확인한다. |
| 404 | `NOT_FOUND` | 없는 항목과 다른 사용자의 항목은 동일하게 처리한다. |
| 409 | `IDEMPOTENCY_CONFLICT` | 본문을 변경한 새 작업에는 새 키를 쓴다. |
| 409 | `REQUEST_IN_PROGRESS` | 진행 중인 작업이 끝나면 같은 키로 재시도한다. |
| 409 | `STALE_VERSION` | 현재 조건을 다시 읽고 최신 버전으로 진행한다. |
| 422 | `INVALID_INPUT`, `MOCK_NOT_CONFIGURED` | 입력·커서 또는 모의 질문 조합과 기준일을 확인한다. |
| 422 | `UNVERIFIABLE_REQUIRED`, `SQL_REJECTED` | 필수 조건을 수정하거나 검색 범위를 줄인다. |
| 429 | `LOGIN_LIMITED` | `Retry-After`에 표시된 초만큼 기다린다. |
| 500 | `INTERNAL_ERROR` | 요청 ID와 함께 담당자에게 알린다. |
| 502 | `INVALID_AI_RESPONSE`, `INVALID_SEARCH_RESPONSE` | 응답 검증 실패를 안내하고 기존 결과를 유지한다. |
| 503 | `AUTH_UNAVAILABLE`, `CONVERSATION_UNAVAILABLE`, `SEARCH_UNAVAILABLE` | 해당 저장소나 검색 DB 복구 후 재시도한다. |
| 504 | `AI_TIMEOUT`, `SEARCH_TIMEOUT` | 조건 추출 또는 검색 지연을 안내하고 재시도를 제공한다. |

자동 재시도 여부는 `error.retryable`을 확인한다. AI 오류 코드는 조건 추출기 연동을 위해 정의돼 있다. 현재 기본 추출기는 원격 AI를 호출하지 않는다.
