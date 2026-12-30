import json
from contextlib import nullcontext
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import source_db
from app.api.dependencies.conversations import services
from app.first_search.contracts import Criteria, SearchRejected, SearchUnavailable
from app.first_search.mocks import MockAI
from app.first_search.service import FirstSearch, validate_references
from app.main import create_app
from app.search import runner
from app.search.service import DatabaseSearch

DB_DIR = Path(__file__).parents[2] / "db"
PAPER = {"id": "p", "field": "top_first_author_count", "operator": "gte", "value": 1, "years": 2}
ROBOTICS = {"id": "f", "field": "research_field", "operator": "eq", "value": "로봇"}
SCI = {"id": "s", "field": "sci_paper_count", "operator": "gte", "value": 3}


def criteria(*items, op="and", preferred=()):
    return Criteria.model_validate(
        {"as_of": "2026-12-31", "required": {"op": op, "items": list(items)}, "preferred": list(preferred)}
    )


def search(db, wanted):
    matches = DatabaseSearch(lambda: nullcontext(db)).search(wanted)
    validate_references(matches, wanted)
    return matches


def unknown(matches):
    return {(u.criterion_id, u.application_id) for u in matches.unverifiable}


@pytest.fixture
def local_source(monkeypatch):
    """원천 DB 접속 설정이 테스트용 DB를 가리키게 한다. 회사 DB에는 접속하지 않는다."""
    with psycopg.connect(connect_timeout=3) as conn:
        info = conn.info
        values = {"HOST": info.host, "PORT": info.port, "NAME": info.dbname, "USER": info.user}
        for name, value in {**values, "PASSWORD": info.password or "unused", "MAPPING": ""}.items():
            monkeypatch.setenv(f"SOURCE_DB_{name}", str(value))


def test_matches_with_evidence_and_unknown(db):
    matches = search(db, criteria(ROBOTICS, PAPER))
    assert [(r.application_id, r.research_field) for r in matches.items] == [("A02", "로봇"), ("A09", "로봇")]
    assert [(e.type, e.id, e.criterion_id) for e in matches.items[0].evidence] == [
        ("profile", "profile-A02", "f"),
        ("paper", "R03", "p"),
    ]
    assert unknown(matches) == {("p", "A04")}


def test_preferred_and_undecided_rules(db):
    matches = search(db, criteria(ROBOTICS, preferred=[PAPER, SCI]))
    assert {r.application_id: r.matched_preferred for r in matches.items} == {"A02": ["p"], "A04": [], "A09": ["p"]}
    assert unknown(matches) == {("s", None), ("p", "A04")}


def test_irrelevant_unknown_is_not_reported(db):
    matches = search(db, criteria(ROBOTICS, PAPER, op="or"))
    assert "A04" in {r.application_id for r in matches.items}
    assert unknown(matches) == {("p", "A05"), ("p", "A10")}


def test_zero_threshold_still_has_evidence(db):
    matches = search(db, criteria({**PAPER, "value": 0}))
    assert len(matches.items) == 10 and all(row.evidence for row in matches.items)


def test_response_has_no_names(db):
    assert "김민준" not in search(db, criteria(PAPER)).model_dump_json()


def test_works_through_a_mapping_file(db, monkeypatch, tmp_path):
    for table in source_db.TABLES:
        db.execute(f"ALTER TABLE {table} RENAME TO original_{table}")
    mapping = tmp_path / "mapping.sql"
    mapping.write_text(
        "-- 이름만 바꾼다. 100%\n"
        + ",\n".join(f"{t} AS (SELECT * FROM original_{t})" for t in sorted(source_db.TABLES)),
        encoding="utf-8",
    )
    monkeypatch.setenv("SOURCE_DB_MAPPING", str(mapping))
    assert [r.application_id for r in search(db, criteria(ROBOTICS, PAPER)).items] == ["A02", "A09"]


def test_too_many_rows_are_rejected_not_truncated(db, monkeypatch):
    monkeypatch.setenv("SEARCH_MAX_ROWS", "10")
    assert len(runner.fetch("SELECT * FROM applicants", connect=lambda: nullcontext(db))) == 10
    monkeypatch.setenv("SEARCH_MAX_ROWS", "9")
    with pytest.raises(SearchRejected):
        runner.fetch("SELECT * FROM applicants", connect=lambda: nullcontext(db))


def test_keeps_order(db):
    sql = "SELECT apply_no FROM applicants ORDER BY apply_no DESC"
    rows = runner.fetch(sql, connect=lambda: nullcontext(db))
    assert [r["apply_no"] for r in rows] == [f"A{n:02}" for n in range(10, 0, -1)]


def test_database_errors_do_not_leak_values(db):
    with pytest.raises(SearchRejected) as error:
        runner.fetch("SELECT name::int FROM applicants", connect=lambda: nullcontext(db))
    assert "김민준" not in str(error.value) and error.value.__cause__ is None


def test_timeout(local_source, monkeypatch):
    monkeypatch.setenv("SEARCH_TIMEOUT_MS", "50")
    monkeypatch.setattr(runner.guard, "check", lambda sql: sql)  # 검사를 통과했다고 가정한다.
    with pytest.raises(TimeoutError):
        runner.fetch("SELECT pg_sleep(5)")


@pytest.mark.parametrize(
    "name,value",
    [("PORT", "1"), ("HOST", ""), ("MAPPING", "/없는/파일.sql")],
    ids=["연결 실패", "접속 정보 없음", "매핑 파일 없음"],
)
def test_unavailable_source_is_distinguished(local_source, monkeypatch, name, value):
    monkeypatch.setenv(f"SOURCE_DB_{name}", value)
    with pytest.raises(SearchUnavailable):
        runner.fetch("SELECT apply_no FROM applicants")


def test_connection_lost_during_search(local_source, monkeypatch):
    monkeypatch.setattr(runner.guard, "check", lambda sql: sql)  # 검사를 통과했다고 가정한다.
    with pytest.raises(SearchUnavailable):
        runner.fetch("SELECT pg_terminate_backend(pg_backend_pid())")


def test_guard_runs_before_connecting():
    def connect():
        raise AssertionError("검사 전에 접속했습니다.")

    with pytest.raises(SearchRejected):
        runner.fetch("SELECT * FROM app.users", connect=connect)


def load(conn):
    for name in ("schema.sql", "seed.sql", "reader.sql"):
        conn.execute((DB_DIR / name).read_text(encoding="utf-8"))


def test_reader_cannot_see_accounts_or_write(database):
    """B의 migration과 C의 가상 데이터를 함께 넣은 DB에서 검색 계정의 권한을 확인한다."""
    load(database)
    with database.transaction(force_rollback=True):
        database.execute("SET LOCAL ROLE search_reader")
        assert database.execute("SELECT count(*) FROM applicants").fetchone() == (10,)
        for sql in ("SELECT * FROM app.users", "SELECT * FROM app.messages", "DELETE FROM applicants"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), database.transaction():
                database.execute(sql)


@pytest.mark.parametrize(
    "question,case_id",
    [
        ("최근 2년 내 유명학회에 1저자로 논문을 낸 교수", "paper-2y"),
        ("최근 2년 내 유명학회 1저자 논문이 2편 이상인 교수", "paper-2y-min-2"),
        ("로봇 분야에서 최근 3년 내 유명학회에 1저자로 논문을 낸 교수", "robotics-paper-3y"),
        ("데이터베이스 분야에서 최근 2년 내 유명학회에 1저자로 논문을 낸 교수", "empty-result"),
    ],
)
def test_m1_question_to_result(database, local_source, question, case_id):
    """M1: 질문 입력 → 조건 확정 → SQL 조회 → 결과와 근거 반환을 HTTP로 확인한다."""
    load(database)
    expected = next(
        c for c in json.loads((DB_DIR / "expected.json").read_text(encoding="utf-8")) if c["id"] == case_id
    )
    app = create_app()
    app.dependency_overrides[services] = lambda: FirstSearch(MockAI(), DatabaseSearch())
    origin = "https://test.example"
    with TestClient(app, base_url=origin, headers={"Origin": origin}) as client:

        def post(path, body, status):
            response = client.post(path, json=body, headers={"Idempotency-Key": str(uuid4())})
            assert response.status_code == status, response.text
            return response.json()

        login = post("/api/auth/login", {"username": "alice", "password": "test-only"}, 200)
        client.headers["X-CSRF-Token"] = login["csrf_token"]
        path = "/api/conversations/" + post("/api/conversations", {}, 201)["conversation_id"]
        draft = post(path + "/messages", {"content": question, "as_of": "2026-12-31"}, 201)["draft"]
        selection = {key: draft[key] for key in ("draft_id", "revision")}
        version = post(path + "/criteria/confirm", selection, 200)["criteria_version"]
        search_body = {"criteria_version": version, "scope": {"type": "initial"}, "limit": 2}
        page = post(path + "/search", search_body, 201)

        items = page["items"]
        assert page["total"] == len(expected["apply_nos"])
        while page["next_cursor"]:
            url = f"{path}/results/{page['result_id']}"
            page = client.get(url, params={"limit": 2, "cursor": page["next_cursor"]}).json()
            items += page["items"]

    assert [item["application_id"] for item in items] == expected["apply_nos"]
    papers = sorted(e["id"] for item in items for e in item["evidence"] if e["type"] == "paper")
    assert papers == expected["evidence"].get("achievements", [])
    assert sorted(u["application_id"] for u in page["unverifiable"]) == expected["unknown_apply_nos"]
