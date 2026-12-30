# B-03 대화와 사용자 메시지

B-02의 PostgreSQL 세션을 사용한다. [인증 설정](../README.md#b-02-postgresql-인증)에 따라 DB를 지정하고 기존 B-02 설치에서도 `python -m app.auth_admin migrate`를 다시 실행한다. 이 명령은 등록된 마이그레이션을 순서대로 적용한다. B-03에서 추가하는 테이블은 `app.conversations`와 `app.messages`다. 메모리 전용 로그인으로는 영속 대화에 접근할 수 없다.

## 요청 순서

| 메서드와 경로 | 본문 또는 쿼리 | 성공 응답 |
|---|---|---|
| `POST /api/conversations` | `{}` 또는 `{"title":"교수 검색"}` | 201 대화 객체. 기본 제목은 새 대화 |
| `GET /api/conversations` | limit, cursor | 200 본인의 대화 목록, 생성 역순 |
| `GET /api/conversations/{cid}` | 대화 UUID | 200 대화 객체 |
| `POST /api/conversations/{cid}/messages` | 아래 예시 | 201 저장한 사용자 메시지 |
| `GET /api/conversations/{cid}/messages` | limit, cursor | 200 메시지 목록, 작성순 |

모든 요청에 세션 쿠키가 필요하다. POST는 로그인한 출처의 `Origin`, 로그인 또는 `/api/auth/me`에서 받은 `X-CSRF-Token`, 요청별 `Idempotency-Key`를 보낸다. 대화 ID는 생성 응답의 `conversation_id`다. 요청에 소유자 ID나 발화자 역할을 넣지 않는다.

### 메시지 저장 예시

```json
{"content":"인공지능 분야 교수를 찾아줘.","as_of":"2026-12-01"}
```

```json
{
  "user_message_id":"d5139b69-9abe-4ca8-9769-63ba1bb27b8b",
  "content":"인공지능 분야 교수를 찾아줘.",
  "as_of":"2026-12-01",
  "created_at":"2026-12-01T01:00:00Z"
}
```

본문은 공백만으로 구성할 수 없으며 최대 16,000자다. 기준일 생략 시 첫 저장 시점의 한국 날짜를 적용한다. 목록에서는 같은 ID가 `message_id`이고 `role`은 `user`다. 지원하는 검색 질문에는 [B-04 모의 조건 카드](FIRST_SEARCH.md)와 assistant_message_id가 추가된다.

목록은 `items`와 `next_cursor`를 반환한다. 기본 limit는 20, 범위는 1~100이다. 다음 요청에 같은 목록의 next_cursor를 cursor로 전달하고 값이 null이면 종료한다.

## 재시도와 오류

- 요청 키는 공백 없는 출력 가능 ASCII 1~128자다. 사용자와 경로별로 고유하며 데이터가 유지되는 동안 재사용을 검사한다. 같은 키와 같은 유효 입력은 기존 ID와 시각을 포함한 201을 다시 반환한다. 기본 제목과 명시한 동일 제목은 같은 입력이다.
- 같은 키로 다른 제목, 메시지 원문 또는 기준일을 보내면 409 `IDEMPOTENCY_CONFLICT`다. 처리 중인 요청은 409 `REQUEST_IN_PROGRESS`이며 같은 키로 재시도한다.
- 세션이 없으면 401, 출처 또는 CSRF 검증 실패는 403이다. 타인의 대화와 없는 대화는 모두 404다. 다른 목록의 커서나 잘못된 입력은 422다.
- 저장소를 사용할 수 없으면 503이다. DB 복구 후 원래 키로 재시도한다.

## 검증

전용 PostgreSQL 테스트 클러스터에서 `AUTH_TEST_POSTGRES=1 python -m pytest -q`를 실행한다. 테스트 계정은 임시 DB 생성 권한이 필요하다. CI에서는 PostgreSQL 워크플로가 인증과 대화 테스트를 함께 실행한다.
