# M2 프론트엔드 연동 명세

**v0.2 B 구현 · 미배포** | [OpenAPI 3.1과 전체 JSON 예시](M2.openapi.json) · [저장 구조와 처리 순서](M2_DESIGN.md) · [기존 M1 API](https://github.com/flash21-internship/backend/blob/dev/docs/API.md)

**어떤 요청을 보내야 하나요?** 추가 조건을 적용하려면 범위를 선택하고 조건을 확정한 뒤 검색합니다. 이전 탭으로 돌아갈 때는 저장된 결과를 열고 선택만 기록합니다. 검색을 다시 실행할 필요가 없습니다.

### 로컬에서 확인하기

1. 앱 전용 PostgreSQL에 `python -m app.auth_admin migrate`로 005까지 적용합니다.
2. 등록된 M1 예문으로 저장과 복원만 확인하려면 `FIRST_SEARCH_BACKEND=mock`을 사용합니다. 테스트 데이터는 [OpenAPI](M2.openapi.json)의 `content.application/json.example`에서 가져올 수 있습니다.
3. SQL로 범위 제한을 확인하려면 `FIRST_SEARCH_BACKEND=database`로 실행합니다. 조회에 실패해도 모의 데이터로 자동 전환하지 않습니다.

## 1. 화면에서 호출하는 순서

모든 경로 앞에 `/api/conversations/{cid}`를 붙인다. `cid`와 `rid`는 UUID다. 로그인 세션 쿠키를 유지한다. POST는 JSON, 동일 출처, `X-CSRF-Token`, `Idempotency-Key`가 필요하다. 키는 공백 없는 출력 가능 ASCII 1~128자이며 작업마다 새로 만든다.

| 화면 동작 | 요청 | 성공 | M1 대비 |
|---|---|---|---|
| 대화 열기·새로고침 | GET `/results` | 200 History | 신규 |
| 조건 카드 확정 | POST `/criteria/confirm` | 200 Confirmation | scope 추가 |
| 확정본 실행 | POST `/search` | 201 ResultPage | 범위 확장 |
| 결과 열기·페이지 이동 | GET `/results/{rid}` | 200 ResultPage | 조건 스냅샷과 범위 추가 |
| 탭 선택·기본 복귀 저장 | POST `/result-selection` | 200 State | 신규 |

메시지 전송과 초안 수정은 M1 그대로 사용한다. 카드 취소는 기존 POST `/criteria/cancel`에 `draft_id`, `revision`을 보내고 204를 받는다. 취소는 확정 전까지만 가능하다. 이미 확정한 조건과 직전 성공 결과는 서로 다른 상태다.

## 2. 범위 선택과 조건 확정

| scope.type | 추가 필드 | UI 의미 |
|---|---|---|
| `initial` | 없음 | 첫 검색 또는 필수 조건을 바꿔 기본 후보군 재생성 |
| `base` | `candidate_version` | 현재 기본 후보군 전체에서 추가 조건 적용 |
| `result` | `candidate_version`, `result_id` | 현재 후보군 내 특정 결과에서 더 좁히기 |

[M2-1 합의](MILESTONES.md#m2-decisions)에 따라 범위 지정이 없는 추가 검색은 직전 결과(현재 선택한 결과)를 기본으로 한다. 이력에서 R2를 선택했다면 R2의 ID를 담은 `result`를 보낸다. 기본 후보군을 보고 있거나 사용자가 기본 전체를 명시하면 `base`를 보낸다. 추가와 교체 의도가 불분명하면 확정 전에 다시 묻는다. [신뢰도 기반 재질문](../ROADMAP.md#b07-confidence)은 M3 B-07에서 구현한다.

 기본 조건 교체는 별도 명시 동작으로 둔다. 범위 유형은 LLM이 자동 확정하지 않는다. 후속 카드에는 **추가 조건**을 표시한다. 기본 조건 교체 시에는 새 기준으로 쓸 **전체 조건**을 보여 준다. 첫 검색 외에는 M2 클라이언트가 범위를 생략하지 않는다. M1의 범위 생략은 `initial`로 취급한다.

아래 예시는 기본 R1 → R2 → R3 순서다. R2에서 더 좁히려면 POST `/criteria/confirm`에 다음 본문을 보낸다.

```json
{
  "draft_id": "00000000-0000-4000-8000-000000000009",
  "revision": 1,
  "scope": {
    "type": "result",
    "candidate_version": 1,
    "result_id": "00000000-0000-4000-8000-000000000002"
  }
}
```

확정 응답의 최상위 `candidate_version`은 현재 성공한 기본 후보군 버전이다. 최초 성공 전에는 null이다.

```json
{
  "criteria_version": 3,
  "candidate_version": 1,
  "search_required": true,
  "scope": {
    "type": "result",
    "candidate_version": 1,
    "result_id": "00000000-0000-4000-8000-000000000002"
  }
}
```

POST `/search`에는 확정 응답의 `criteria_version`과 `scope`를 그대로 복사한다. 확정 요청과 검색 요청에는 각각 다른 키를 쓴다.

```json
{
  "criteria_version": 3,
  "scope": {
    "type": "result",
    "candidate_version": 1,
    "result_id": "00000000-0000-4000-8000-000000000002"
  },
  "limit": 20
}
```

기본에서 다시 좁히려면 새 초안을 확정할 때 `{"type":"base","candidate_version":1}`을 사용한다. 첫 검색·기본 교체는 `{"type":"initial"}`이다. 한 확정본에는 한 범위만 연결된다. 범위를 바꾸려면 다시 확정한다. 단순 기본 복귀는 검색이나 재확정이 필요 없다.

## 3. 이력과 선택 복원

GET `/results`의 `items`는 전체 버전의 결과 요약을 최신 번호부터 반환한다. 아래는 R3 생성 직후다. 첫 페이지에 활성 결과가 없어도 `active_result_id`로 상세를 직접 요청한다.


```json
{
  "candidate_version": 1,
  "root_result_id": "00000000-0000-4000-8000-000000000001",
  "active_result_id": "00000000-0000-4000-8000-000000000003",
  "selection_revision": 3,
  "items": [
    {
      "result_id": "00000000-0000-4000-8000-000000000003",
      "label": "R3",
      "source": "database",
      "criteria_version": 3,
      "candidate_version": 1,
      "base_result_id": "00000000-0000-4000-8000-000000000002",
      "scope": {
        "type": "result",
        "candidate_version": 1,
        "result_id": "00000000-0000-4000-8000-000000000002"
      },
      "total": 1,
      "unverifiable_total": 0
    },
    {
      "result_id": "00000000-0000-4000-8000-000000000002",
      "label": "R2",
      "source": "database",
      "criteria_version": 2,
      "candidate_version": 1,
      "base_result_id": "00000000-0000-4000-8000-000000000001",
      "scope": {
        "type": "base",
        "candidate_version": 1
      },
      "total": 2,
      "unverifiable_total": 0
    },
    {
      "result_id": "00000000-0000-4000-8000-000000000001",
      "label": "R1",
      "source": "database",
      "criteria_version": 1,
      "candidate_version": 1,
      "base_result_id": null,
      "scope": {
        "type": "initial"
      },
      "total": 3,
      "unverifiable_total": 0
    }
  ],
  "pending_search": null,
  "next_cursor": null
}
```

### 결과 상세

GET `/results/{rid}`와 POST `/search`의 성공 응답은 같은 구조다.


```json
{
  "result_id": "00000000-0000-4000-8000-000000000003",
  "label": "R3",
  "source": "database",
  "criteria_version": 3,
  "candidate_version": 1,
  "base_result_id": "00000000-0000-4000-8000-000000000002",
  "scope": {
    "type": "result",
    "candidate_version": 1,
    "result_id": "00000000-0000-4000-8000-000000000002"
  },
  "total": 1,
  "unverifiable_total": 0,
  "criteria": {
    "as_of": "2026-12-31",
    "required": {
      "op": "and",
      "items": [
        {
          "id": "f1",
          "field": "research_field",
          "operator": "eq",
          "value": "로봇"
        }
      ]
    },
    "preferred": []
  },
  "items": [
    {
      "application_id": "2",
      "research_field": "로봇",
      "evidence": [
        {
          "id": "p2",
          "type": "profile",
          "title": "연구 분야 · 로봇",
          "criterion_id": "f1"
        }
      ],
      "matched_preferred": []
    }
  ],
  "unverifiable": [],
  "next_cursor": null
}
```

- `root_result_id`는 현재 기본 후보군의 저장 결과다. `base_result_id`는 각 결과가 참조한 **직접 부모**다. 최초·교체 결과는 부모가 null이다. 기본 탭은 루트와 같은 결과이므로 중복 표시하지 않아도 된다.
- `active_result_id`는 마지막으로 서버가 선택한 결과다. 첫 성공 전에는 두 ID와 `candidate_version`이 모두 null이고 `selection_revision`은 0이다. 결과가 0건이어도 성공하면 유효한 ID가 생긴다.
- `pending_search`는 최신 확정본에 아직 결과가 없을 때의 Search 본문이다. 실행 중 여부를 뜻하지 않는다. 새로고침 시 기존 결과와 ‘검색 실행’ 버튼을 함께 보여 준다. 자동 제출하지 않는다.
- `criteria`는 해당 결과에 적용한 카드다. 이전 조건은 부모 결과를 따라가며 조회한다. 서로 다른 단계에서 같은 조건 ID가 나올 수 있으므로 근거는 결과별로 묶는다.
- 두 GET은 `limit` 1~100, 기본 20이다. 첫 호출은 `cursor`를 생략하고 이후 같은 목록의 `next_cursor`를 URL 인코딩해 보낸다. null이면 끝이다. 탭 전환 시 이전 커서를 재사용하지 않는다.
- `total`은 전체 충족 건수다. `unverifiable`은 각 페이지에 반복되며 `unverifiable_total`은 지원서 ID가 있는 확인 불가 건의 중복 제거 수다. 합산하지 않는다. `application_id`는 문자열로 유지한다.
- 출처는 `database`일 때 ‘DB 공식 데이터’, `mock`일 때 ‘모의 데이터’다. 메시지의 `intent`와 결과 출처는 독립적이다. 문서·일반 AI 배지는 해당 응답 계약이 마련될 때 연결한다.

### 기본 복귀와 탭 선택

POST `/result-selection`으로 기본 복귀를 저장한다.

```json
{"selection_revision":3,"target":{"type":"base","candidate_version":1}}
```

성공 응답은 다음과 같다.

```json
{
  "candidate_version":1,
  "root_result_id":"00000000-0000-4000-8000-000000000001",
  "active_result_id":"00000000-0000-4000-8000-000000000001",
  "selection_revision":4
}
```

R2를 선택할 때는 최신 `selection_revision`과 `target={"type":"result","candidate_version":1,"result_id":"00000000-0000-4000-8000-000000000002"}`를 보낸다. 이전 후보군 버전은 상세 GET으로 열람만 허용한다. GET은 선택을 변경하지 않는다.

선택 대상 상세를 먼저 불러오고 선택 저장까지 성공하면 화면을 교체한다. 검색 성공 뒤에는 이력을 새로 읽어 선택 버전을 갱신한다. 검색·선택 처리 중 중복 클릭을 막고 대화 변경 시 늦게 도착한 응답을 무시한다. 응답 유실 후 재시도한 경우 최신 GET 상태를 우선한다.

## 4. 오류와 복구

```json
{"error":{"code":"STALE_VERSION","message":"검색 범위와 조건을 다시 확인해 주세요.","retryable":false},"request_id":"00000000-0000-4000-8000-000000000008"}
```

| HTTP | 코드 | 화면 처리 |
|---|---|---|
| 401 / 403 | UNAUTHENTICATED / FORBIDDEN | 세션 또는 CSRF 확인 |
| 404 | NOT_FOUND | 타인·다른 대화·없는 결과를 구분하지 않고 이력 갱신 |
| 409 | STALE_VERSION | 조건·이력 다시 조회 후 범위 재확인. 자동으로 기본 검색하지 않음 |
| 409 | REQUEST_IN_PROGRESS | 잠시 뒤 원래 요청을 같은 키로 재시도 |
| 409 | IDEMPOTENCY_CONFLICT | 키와 본문 불일치. 변경한 작업에는 새 키 사용 |
| 422 | INVALID_INPUT / UNVERIFIABLE_REQUIRED / SQL_REJECTED / MOCK_NOT_CONFIGURED | 범위·커서·카드·모의 조건 확인 |
| 502 | INVALID_SEARCH_RESPONSE / INVALID_AI_RESPONSE | 기존 결과 유지, 요청 ID 표시 |
| 503 / 504 | SEARCH_UNAVAILABLE / SEARCH_TIMEOUT 등 | 검색 실패와 조건 추출 실패를 구분하고 해당 단계만 재시도 |
| 500 | INTERNAL_ERROR | 기존 결과와 요청 ID 보존 |

응답 유실 또는 `error.retryable=true`이면 동일 경로·본문·키를 유지한다. 검색 실패 후 확정부터 다시 보내지 않는다. 범위·페이지 크기 등 본문이 바뀌면 새 키가 필요하다. 재시도 정보에 대화 ID를 포함하고 로그아웃 시 폐기한다.

## 5. Antigravity 적용 지점

1. `src/services/api.js`에서 기존 요청 래퍼와 키 처리를 재사용한다. confirm에 scope를 추가하고 검색, 이력, 선택을 분리한다.
2. `src/utils/criteriaModel.js`의 `normalizeLiveResult`에서 UUID를 탭 식별자로 쓴다. `label`은 표시 전용이다. 후보군 버전으로 번호를 추정하지 않는다.
3. `src/App.jsx`에서 대화별 이력과 표시 결과, 다음 검색 범위, 재시도 본문을 분리한다. `CandidateWorkspace.jsx`에 버전과 탭을 연결한다.
4. 서버 적용 전에는 테스트에서만 예시를 주입한다. 전체 지원서 ID 목록을 브라우저가 만들거나 전송하지 않는다.
