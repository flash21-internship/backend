import json
import os
from contextlib import nullcontext
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import source_db
from app.first_search.contracts import Criteria, SearchRejected, SearchUnavailable
from app.first_search.service import validate_references
from app.main import create_app
from app.search import runner
from app.search.service import DatabaseSearch

DB_DIR = Path(__file__).parents[2] / "db"
EXPECTED = json.loads((DB_DIR / "expected.json").read_text(encoding="utf-8"))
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


def test_paper_count_passes_the_guard_and_returns_evidence(db):
    db.execute("INSERT INTO code_labels VALUES ('index', 'K1', 'SCIE')")
    value = {"min_count": 2, "authors": ["1저자", "교신저자"], "indexes": ["SCIE", "KCI"]}
    matches = search(db, criteria({"id": "n", "field": "paper_count", "operator": "gte", "value": value, "years": 4}))
    assert {r.application_id: [e.id for e in r.evidence] for r in matches.items}["A03"] == ["J03", "J04", "R04", "R05"]


def test_unknown_group_is_asked_and_the_answer_is_used(db):
    db.execute("DELETE FROM code_labels WHERE kind = 'group'")
    db.execute("INSERT INTO code_labels VALUES ('group', 'F1', '이공')")
    db.execute("UPDATE applicants SET field_code = NULL WHERE apply_no = 'A08'")
    rule = {"id": "g", "field": "field_group", "operator": "eq", "value": {"group": "이공"}}
    asked = {u.application_id: u.ask_group_of for u in search(db, criteria(rule)).unverifiable}
    assert asked == {"A02": "로봇", "A04": "로봇", "A09": "로봇", "A08": None}  # A08은 모집 분야를 몰라 물을 수 없다.

    rule["value"]["answers"] = {"로봇": "이공"}
    matches = search(db, criteria(rule))
    assert {"A02", "A04", "A09"} <= {r.application_id for r in matches.items}
    assert [u.application_id for u in matches.unverifiable] == ["A08"]


def by_applicant(matches):
    return {u.application_id: u for u in matches.unverifiable}


def test_unknowns_are_asked_with_records_and_answers_are_used(db):
    degree = {"id": "d", "field": "degree", "operator": "eq", "value": {"level": "박사", "major": "컴퓨터공학"}}
    before = search(db, criteria(degree))
    asked = by_applicant(before)
    assert set(asked) == {"A05", "A08", "A10"}
    assert [(r.id, r.title) for r in asked["A08"].records] == [("E09", "박사")]  # 전공 누락

    # A02는 확실히 미충족, A01은 확실히 충족이라 답으로 바꿀 수 없다.
    degree["decisions"] = {"A05": True, "A08": False, "A02": True, "A01": False}
    after = search(db, criteria(degree))
    assert {r.application_id for r in after.items} == {r.application_id for r in before.items} | {"A05"}
    assert set(by_applicant(after)) == {"A10"}
    confirmed = next(r for r in after.items if r.application_id == "A05")
    assert [e.title for e in confirmed.evidence] == ["사용자가 충족으로 확인함"]


def test_open_ended_career_is_counted_only_after_the_answer(db):
    rule = {"id": "c", "field": "career", "operator": "gte", "value": {"workplace": "산업체", "min_years": 5}}
    asked = by_applicant(search(db, criteria(rule)))
    assert {k: u.ask_ongoing for k, u in asked.items()} == {"A03": True, "A06": False, "A09": True}
    assert [r.id for r in asked["A03"].records] == ["C05"]

    rule["value"]["ongoing"] = True
    after = search(db, criteria(rule))
    assert [r.application_id for r in after.items] == ["A01", "A03", "A08", "A09"]
    assert {k: u.ask_ongoing for k, u in by_applicant(after).items()} == {"A06": False}


def test_paper_unknown_lists_the_paper(db):
    asked = by_applicant(search(db, criteria(PAPER)))
    assert [r.id for r in asked["A04"].records] == ["R08"]


def test_scie_count_change_updates_results_and_reasons(db):
    """게재일 없는 논문(J05) 한 편은 1편 조건에서만 결과를 바꿀 수 있다."""
    scie = {**PAPER, "field": "scie_first_author_count"}
    one = search(db, criteria(scie))
    assert [r.application_id for r in one.items] == ["A01", "A02", "A03"]
    [issue] = one.unverifiable
    assert (issue.application_id, issue.criterion_id) == ("A05", "p")
    assert issue.reason == "논문의 학술지 분류, 저자 구분 또는 게재일을 확인할 수 없음"
    assert [r.id for r in issue.records] == ["J05"]

    two = search(db, criteria({**scie, "value": 2}))
    assert [(r.application_id, [e.id for e in r.evidence]) for r in two.items] == [("A03", ["J03", "J04"])]
    assert two.unverifiable == []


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
    # 유저 이름이 app이면 테이블이 public이 아닌 app 스키마에 만들어져 검색 계정이 볼 수 없다.
    conn.execute("SET search_path TO public")
    for name in ("schema.sql", "seed.sql", "reader.sql"):
        conn.execute((DB_DIR / name).read_text(encoding="utf-8"))


def check_reader(conn):
    assert conn.execute("SELECT count(*) FROM applicants").fetchone() == (10,)
    for sql in ("SELECT * FROM app.users", "SELECT * FROM app.messages", "DELETE FROM applicants"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute(sql)


def test_reader_cannot_see_accounts_or_write(database):
    """권한은 읽기 전용 연결 옵션 없이도 제한돼야 한다."""
    load(database)
    with database.transaction(force_rollback=True):
        database.execute("SET LOCAL ROLE search_reader")
        check_reader(database)
    if password := os.getenv("TEST_SEARCH_READER_PASSWORD"):
        with psycopg.connect(user="search_reader", password=password) as reader:
            assert reader.execute("SELECT session_user").fetchone() == ("search_reader",)
            check_reader(reader)


BY_ID = {case["id"]: case for case in EXPECTED}


@pytest.mark.parametrize(
    "question_id,answer_id",
    [pytest.param(key, key, id=key) for key in BY_ID]
    + [
        pytest.param("paper-2y", "paper-2y-min-2", id="edit-paper-count"),
        pytest.param("scie-paper-2y", "scie-paper-2y-min-2", id="edit-scie-count"),
    ],
)
def test_m1_question_to_result(database, local_source, monkeypatch, question_id, answer_id):
    """M1: 질문 입력 → 조건 수정·확정 → SQL 조회 → 결과와 근거 반환."""
    load(database)
    question, expected = BY_ID[question_id], BY_ID[answer_id]
    monkeypatch.setenv("FIRST_SEARCH_BACKEND", "database")
    if password := os.getenv("TEST_SEARCH_READER_PASSWORD"):
        monkeypatch.setenv("SOURCE_DB_USER", "search_reader")
        monkeypatch.setenv("SOURCE_DB_PASSWORD", password)
    app = create_app()
    origin = "https://test.example"
    with TestClient(app, base_url=origin, headers={"Origin": origin}) as client:

        def post(path, body, status):
            response = client.post(path, json=body, headers={"Idempotency-Key": str(uuid4())})
            assert response.status_code == status, response.text
            return response.json()

        login = post("/api/auth/login", {"username": "alice", "password": "test-only"}, 200)
        client.headers["X-CSRF-Token"] = login["csrf_token"]
        path = "/api/conversations/" + post("/api/conversations", {}, 201)["conversation_id"]
        draft = post(path + "/messages", {"content": question["question"], "as_of": question["reference_date"]}, 201)["draft"]
        selection = {key: draft[key] for key in ("draft_id", "revision")}
        if question_id != answer_id:
            required = draft["required"]
            assert required["items"][0]["value"] == 1
            required["items"][0]["value"] = 2
            edit = client.patch(
                path + "/criteria",
                json={**selection, "required": required},
                headers={"Idempotency-Key": str(uuid4())},
            )
            assert edit.status_code == 200, edit.text
            draft = edit.json()
            selection["revision"] = draft["revision"]
        version = post(path + "/criteria/confirm", selection, 200)["criteria_version"]
        search_body = {"criteria_version": version, "scope": {"type": "initial"}, "limit": 2}
        page = post(path + "/search", search_body, 201)

        items = page["items"]
        assert page["source"] == "database"
        assert page["total"] == len(expected["apply_nos"])
        while page["next_cursor"]:
            url = f"{path}/results/{page['result_id']}"
            page = client.get(url, params={"limit": 2, "cursor": page["next_cursor"]}).json()
            items += page["items"]

    assert [item["application_id"] for item in items] == expected["apply_nos"]
    rules = {rule["field"]: rule["id"] for rule in draft["required"]["items"]}
    paper_field = {"scie": "scie_first_author_count", "kci": "paper_count"}.get(
        answer_id.split("-")[0], "top_first_author_count"
    )
    for table, kind, field in (
        ("achievements", "paper", paper_field),
        ("degrees", "degree", "degree"),
        ("careers", "career", "career"),
    ):
        refs = expected["evidence"].get(table, [])
        owners = dict(database.execute(f"SELECT id, apply_no FROM {table}").fetchall())
        found = sorted(
            (item["application_id"], e["criterion_id"], e["id"])
            for item in items for e in item["evidence"] if e["type"] == kind
        )
        assert found == sorted((owners[ref], rules[field], ref) for ref in refs)
    assert page["unverifiable_total"] == len(expected["unknown_apply_nos"])
    if answer_id == "paper-2y-and-cs-phd":
        assert sorted((u["application_id"], u["criterion_id"]) for u in page["unverifiable"]) == [
            (ref, key) for ref in ("A05", "A10") for key in ("k1", "k2")
        ]
    assert all(u["reason"] and u["records"] for u in page["unverifiable"])
    # 한 지원서에 확인 불가한 조건이 여러 개일 수 있다.
    assert sorted({u["application_id"] for u in page["unverifiable"]}) == expected["unknown_apply_nos"]


def test_only_matching_applications_use_limit(db, monkeypatch):
    monkeypatch.setenv("SEARCH_MAX_ROWS", "2")
    matches = search(db, criteria(ROBOTICS, PAPER))
    assert [r.application_id for r in matches.items] == ["A02", "A09"]
    assert unknown(matches) == {("p", "A04")}
    monkeypatch.setenv("SEARCH_MAX_ROWS", "1")
    with pytest.raises(SearchRejected):
        search(db, criteria(ROBOTICS, PAPER))


def test_field_or_sci_does_not_drop_undecided_applications(db, monkeypatch):
    monkeypatch.setenv("SEARCH_MAX_ROWS", "3")
    matches = search(db, criteria(ROBOTICS, SCI, op="or"))
    assert [r.application_id for r in matches.items] == ["A02", "A04", "A09"]
    assert unknown(matches) == {("s", f"A{n:02}") for n in (1, 3, 5, 6, 7, 8, 10)}

def test_default_limit_excludes_unknown_applications(db):
    # The fixture already includes three matching robotics applications.
    db.execute("""
        INSERT INTO applicants (apply_no, field_code)
        SELECT 'M' || n, 'F2' FROM generate_series(1, 4996) n
    """)
    db.execute("INSERT INTO applicants (apply_no) VALUES ('U1'), ('U2')")
    for size in (4999, 5000):
        matches = search(db, criteria(ROBOTICS))
        assert len(matches.items) == size
        assert unknown(matches) == {("f", "U1"), ("f", "U2")}
        db.execute("INSERT INTO applicants (apply_no, field_code) VALUES (%s, 'F2')", (f"X{size}",))
    with pytest.raises(SearchRejected):
        search(db, criteria(ROBOTICS))


CS_PHD = {"id": "d", "field": "degree", "operator": "eq", "value": {"level": "박사", "major": "컴퓨터공학"}}


@pytest.mark.parametrize(
    "scope,met,unverifiable",
    [
        # 전체에서는 A01, A03, A09가 충족하고 A05, A08, A10이 확인 불가다.
        (["A01", "A02", "A09"], ["A01", "A09"], set()),
        (["A02", "A05"], [], {("d", "A05")}),
        (["A02", "없는 번호", "A01' OR '1'='1"], [], set()),
        ([], [], set()),
    ],
)
def test_search_within_scope(db, scope, met, unverifiable):
    wanted = criteria(CS_PHD)
    matches = DatabaseSearch(lambda: nullcontext(db)).search_within(wanted, frozenset(scope))
    validate_references(matches, wanted)
    assert [r.application_id for r in matches.items] == met
    assert unknown(matches) == unverifiable


def test_scope_applies_to_every_or_branch_and_before_the_limit(db, monkeypatch):
    engine = DatabaseSearch(lambda: nullcontext(db))
    either = criteria(CS_PHD, ROBOTICS, op="or")
    monkeypatch.setenv("SEARCH_MAX_ROWS", "2")
    with pytest.raises(SearchRejected):
        engine.search(either)
    matches = engine.search_within(either, frozenset({"A03", "A04"}))
    assert [r.application_id for r in matches.items] == ["A03", "A04"]


def test_missing_scope_never_searches_everyone():
    with pytest.raises(TypeError):
        DatabaseSearch(lambda: pytest.fail("connected")).search_within(criteria(CS_PHD), None)


def test_follow_up_searches_stay_inside_the_first_result(database, local_source, monkeypatch):
    """M2: 첫 검색 → 그 안에서 좁히기 → 좁힌 결과에서 다시 좁히기 → 기본 후보군에서 다시 찾기."""
    load(database)
    monkeypatch.setenv("FIRST_SEARCH_BACKEND", "database")
    origin = "https://test.example"
    with TestClient(create_app(), base_url=origin, headers={"Origin": origin}) as client:

        def post(path, body):
            response = client.post(path, json=body, headers={"Idempotency-Key": str(uuid4())})
            assert response.is_success, response.text
            return response.json()

        login = post("/api/auth/login", {"username": "alice", "password": "test-only"})
        client.headers["X-CSRF-Token"] = login["csrf_token"]
        path = "/api/conversations/" + post("/api/conversations", {})["conversation_id"]

        def ask(case_id, scope):
            question = {"content": BY_ID[case_id]["question"], "as_of": "2026-12-31"}
            draft = post(path + "/messages", question)["draft"]
            selection = {key: draft[key] for key in ("draft_id", "revision")}
            version = post(path + "/criteria/confirm", {**selection, "scope": scope})["criteria_version"]
            page = post(path + "/search", {"criteria_version": version, "scope": scope})
            assert page["source"] == "database"
            met = [r["application_id"] for r in page["items"]]
            return page, met, sorted({u["application_id"] for u in page["unverifiable"]})

        first, met, _ = ask("scie-paper-2y", {"type": "initial"})
        assert met == ["A01", "A02", "A03"]
        base = {"type": "base", "candidate_version": first["candidate_version"]}
        # 혼자 검색하면 A09도 충족하고 A05, A08, A10이 확인 불가다.
        second, met, unverifiable = ask("cs-phd", base)
        assert (met, unverifiable) == (["A01", "A03"], [])
        narrowed = {**base, "type": "result", "result_id": second["result_id"]}
        assert ask("scie-science-paper-3y", narrowed)[1] == ["A01", "A03"]
        assert ask("industry-5y", narrowed)[1:] == (["A01"], ["A03"])
        assert ask("scie-science-paper-3y", base)[1] == ["A01", "A02", "A03"]
        assert ask("kci-paper-3y-min-3", base)[1:] == ([], ["A03"])
