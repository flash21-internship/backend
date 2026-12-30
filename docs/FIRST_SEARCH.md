# B-04 조건 확인과 첫 검색

**모의 검색 전용**이다. 실제 LLM, 원천 DB, 생성 SQL을 호출하지 않는다. 사용자와 대화, 조건, 검색 결과는 PostgreSQL에 저장한다. 결과의 `source`는 `mock`이다. 채용 판단이나 실데이터 검증에 사용하지 않는다.

## 실행

[인증 설정](../README.md)에 따라 개발 DB를 지정한다. 기존 설치도 `python -m app.auth_admin migrate`를 실행해 003까지 적용한다. [대화 API](CONVERSATIONS.md)로 로그인 후 대화를 만들고, 아래 경로 앞에 `/api/conversations/{cid}`를 붙인다. POST와 PATCH에는 Origin, X-CSRF-Token과 작업마다 새로운 Idempotency-Key가 필요하다. 네트워크 재시도 시에만 같은 키와 본문을 재사용한다.

| 순서 | 요청 | 확인할 내용 |
|---|---|---|
| 1 | `POST /messages` | 아래 예시를 전송한다. 사용자 발화와 카드 안내를 저장한다. 응답의 content는 사용자 원문이다. |
| 2 | `GET /criteria` | 현재 draft와 confirmed를 조회한다. 새 검색 질문은 미확정 초안만 교체한다. |
| 3 | `PATCH /criteria` | 선택 사항. draft_id와 revision에 as_of, required 또는 preferred를 추가한다. 그룹과 배열은 전체 교체한다. |
| 4 | `POST /criteria/confirm` | 최신 draft_id와 revision을 보내 criteria_version을 받는다. 대신 `POST /criteria/cancel`을 호출하면 초안만 폐기하고 204를 반환한다. |
| 5 | `POST /search` | 확정된 버전으로 최초 검색한다. 결과 전체와 근거를 저장한 뒤 첫 페이지를 반환한다. |
| 6 | `GET /results/{result_id}?limit=2&cursor=...` | 직전 next_cursor를 URL 인코딩해 전달한다. 마지막 페이지의 커서는 null이다. |

### 질문 예시

```json
{"content":"최근 2년 내 유명학회에 1저자로 논문을 낸 지원자","as_of":"2026-12-31"}
```

첫 초안의 필수 조건은 아래와 같다. 실제 수정 시에는 응답에서 받은 UUID와 최신 revision을 사용한다.

```json
{"op":"and","items":[{"id":"k1","field":"top_first_author_count","operator":"gte","value":1,"years":2}]}
```

수정 없이 확정한 뒤 아래 요청을 보내고 페이지마다 `limit=2`로 조회하면 `A01·A02`, `A03·A06`, `A09` 순서로 나온다. 근거는 `R01·R03·R04·R05·R10·R14`이며 `A04·A05·A10`은 확인 불가로 구분한다. 편수 기준을 2로 수정하고 확정하면 `A03`만 남는다.

```json
{"criteria_version":1,"scope":{"type":"initial"},"limit":2}
```

## B 담당 범위

- B-02의 로그인 사용자 ID는 인증과 소유권 검사에만 사용한다. B-03의 대화와 메시지는 세션 사용자에게 귀속한다. 지원서나 검색 결과로 서비스 계정을 만들지 않는다.
- B-04의 검색 결과 한 행은 지원서 한 건이다. `application_id`는 검색 서비스가 제공하는 불투명한 문자열이다. 앞자리 0을 유지하며 같은 결과에 ID가 중복되면 저장하지 않는다. 하위 레코드 수로 지원서 수를 계산하지 않는다.
- 결과 행에는 지원서 ID, 연구 분야(선택), 근거, 충족한 우대 조건 ID만 허용한다. 확인 불가 항목은 서비스에서 받은 사유와 조건 ID를 전달한다. B는 판정 결과를 다시 계산하지 않는다.
- 잘못된 결과나 확정 조건에 없는 근거 참조는 502 `INVALID_SEARCH_RESPONSE`로 처리한다. 기존 결과는 유지하고 같은 요청 키로 다시 시도할 수 있다.
- 기존 모의 결과의 이름은 조회와 재시도 응답에서 제외한다. 과거 교수 ID에는 `legacy-mock-`을 붙여 가상 결과에 한해서 표시한다. 실제 지원서와 연결하지 않는다. 기존 저장 데이터를 일괄 수정하지 않는다.

## 모의 연동

[C의 가상 정답](../db/expected.json)에 등록된 7개 질문은 `as_of`를 `2026-12-31`로 지정한다. 생략하면 대화의 기본 기준일이 적용되므로 날짜가 다를 경우 검색 시 422가 반환된다. B는 `apply_nos`의 순서와 문자열을 유지하고 `unknown_apply_nos`는 지원서마다 한 번씩 전달한다. 복합 조건에서 확인 불가 사유가 조건별로 제공되지 않아 첫 번째 분야 외 조건 ID를 대표로 사용한다.

| 조건 | B의 모의 조건 카드 | 근거 유형 |
|---|---|---|
| 유명학회 1저자 논문 | `top_first_author_count`의 `value`에 최소 편수, `years`에 기간 | `paper` |
| 학위 | `degree`의 `value`에 `{"level":"박사","major":"컴퓨터공학"}`, 연산자 `eq` | `degree` |
| 경력 | `career`의 `value`에 `{"workplace":"산업체","min_years":5}`, 연산자 `gte` | `career` |

기존 분야 단독 예시는 [가상 데이터](../db/seed.sql)의 분야별 지원서 번호를 사용한다. 예시 문장과 일치하지 않으면 일반 메시지로 저장한다. 제공되지 않는 검색 조합은 422 `MOCK_NOT_CONFIGURED`로 구분한다. 검색 결과가 실제로 0건인 예시는 201과 빈 배열을 반환한다.

지원정보와 하위 테이블의 연결, 논문 집계, 코드 해석, 자연어 조건 추출은 구현 대상에서 제외했다. [M1 협의 안건](MILESTONES.md)에서 담당자와 규격을 확정한다.
