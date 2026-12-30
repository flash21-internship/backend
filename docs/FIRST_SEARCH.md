# B-04 조건 확인과 첫 검색

**모의 검색 전용**이다. 실제 LLM, 교수 DB, 생성 SQL을 호출하지 않는다. 사용자와 대화, 조건, 검색 결과는 PostgreSQL에 저장한다. 결과의 `source`는 `mock`이다. 채용 판단이나 실데이터 검증에 사용하지 않는다.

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
{"content":"최근 2년 내 유명학회에 1저자로 논문을 낸 교수","as_of":"2026-12-31"}
```

첫 초안의 필수 조건은 아래와 같다. 실제 수정 시에는 응답에서 받은 UUID와 최신 revision을 사용한다.

```json
{"op":"and","items":[{"id":"k1","field":"top_first_author_count","operator":"gte","value":1,"years":2}]}
```

수정 없이 확정 후 아래 요청을 보내면 교수 1·2와 3·6이 두 페이지에 걸쳐 나온다. 전체 근거 논문은 1·2·5·10이며 교수 4·5는 확인 불가로 구분한다. 편수 기준을 2로 수정하고 확정하면 교수 3만 남는다.

```json
{"criteria_version":1,"scope":{"type":"initial"},"limit":2}
```

## 모의 규칙과 연동 경계

- MockAI는 교수 또는 검색이 포함된 문장에서 인공지능·로봇·컴퓨터비전·자연어처리·데이터베이스, 최근 N년 유명학회 1저자 논문 수, SCI 편수를 인식한다. 지원하지 않는 표현은 추출되지 않을 수 있다. 인식된 조건이 없으면 메시지만 저장한다.
- `research_field`는 eq와 문자열, `top_first_author_count`는 gte와 편수 및 years, `sci_paper_count`는 gte와 편수를 사용한다. SCI 정보가 없어 필수 조건이면 확정을 보류한다. 우대 조건은 후보를 제외하지 않는다.
- 필수 그룹은 and/or를 4단계까지 중첩할 수 있다. 우대 조건을 포함해 ID가 고유한 규칙 40개까지 허용한다. 오래된 초안과 버전은 409, 검증 실패는 422다. 잘못된 AI 응답은 502, 시간 초과는 504다. SQL 거부는 주입한 테스트 서비스에서 422로 검증한다.
- [C의 가상 데이터 PR #6](https://github.com/flash21-internship/backend/pull/6)의 네 질문을 독립된 모의 데이터로 검증한다. C의 실제 조회 모듈을 검증하는 테스트는 아니다. 동명이인은 ID로 구분하며 공동 1저자와 중복 제거를 반영한다.
- 같은 확정 버전은 같은 결과를 반환한다. 실패한 검색은 직전 활성 결과를 바꾸지 않는다. 후속 필터, 기본 후보군 복귀와 이력 목록은 B-05·06 범위다.
- 현재 작은 모의 데이터는 DB 트랜잭션 안에서 계산하고 전체 결과를 JSONB로 보관한다. 실제 연동 시 외부 호출을 잠금 구간에서 분리하고 C의 전체 결과 참조와 페이지 규격을 합의한다. FastAPI 의존성 `services`를 통해 모의 구현을 교체할 수 있다.
