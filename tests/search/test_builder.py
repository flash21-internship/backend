import json
from datetime import date
from pathlib import Path

import pytest
from psycopg.rows import dict_row

from app.first_search.contracts import Criteria
from app.search.builder import build

EXPECTED = Path(__file__).parents[2] / "db" / "expected.json"
CASES = json.loads(EXPECTED.read_text(encoding="utf-8"))


def field(id, value):
    return {"id": id, "field": "research_field", "operator": "eq", "value": value}


def paper(id, years=2, count=1):
    return {"id": id, "field": "top_first_author_count", "operator": "gte", "value": count, "years": years}


def degree(id, level="박사", major="컴퓨터공학"):
    return {"id": id, "field": "degree", "operator": "eq", "value": {"level": level, "major": major}}


def career(id, years=5, workplace="산업체"):
    value = {"workplace": workplace, "min_years": years}
    return {"id": id, "field": "career", "operator": "gte", "value": value}


def criteria(*items, op="and", as_of="2026-12-31", preferred=()):
    return Criteria.model_validate(
        {"as_of": as_of, "required": {"op": op, "items": list(items)}, "preferred": list(preferred)}
    )


def run(db, wanted):
    return db.cursor(row_factory=dict_row).execute(*build(wanted)).fetchall()


def split(rows):
    return [r["apply_no"] for r in rows if r["verdict"]], [r["apply_no"] for r in rows if r["verdict"] is None]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_expected_answers(db, case):
    want = case["criteria"]
    items = [field("f", want["field"])] if want["field"] else []
    tables = {}
    if want["paper"]:
        tables[len(items)] = "achievements"
        rule = paper("p", want["paper"]["years"], want["paper"]["min_count"])
        if want["paper"].get("journal_index") == "SCIE":
            rule["field"] = "scie_first_author_count"
        items.append(rule)
    if want["degree"]:
        tables[len(items)] = "degrees"
        items.append(degree("d", **want["degree"]))
    if want["career"]:
        tables[len(items)] = "careers"
        items.append(career("c", want["career"]["min_years"], want["career"]["workplace"]))
    rows = run(db, criteria(*items, as_of=case["reference_date"]))

    assert split(rows) == (case["apply_nos"], case["unknown_apply_nos"])
    for n, table in tables.items():
        evidence = sorted(found["id"] for r in rows if r["verdict"] for found in r[f"found_{n}"])
        assert evidence == case["evidence"].get(table, [])


def test_or_keeps_unknown_only_when_it_matters(db):
    # A04는 논문이 확인 불가지만 로봇 분야라서 OR 조건은 확실히 충족한다.
    rows = run(db, criteria(field("f", "로봇"), paper("p"), op="or"))
    assert split(rows) == (["A01", "A02", "A03", "A04", "A06", "A09"], ["A05", "A10"])


def test_nested_group_and_two_periods(db):
    either = {"op": "or", "items": [field("f1", "인공지능"), field("f2", "로봇")]}
    rows = run(db, criteria(either, paper("p2", 2), paper("p3", 3)))
    assert split(rows) == (["A01", "A02", "A03", "A06", "A09"], ["A04", "A05", "A10"])


def test_preferred_does_not_filter(db):
    rows = run(db, criteria(field("f", "로봇"), preferred=[paper("p")]))
    assert {r["apply_no"]: r["rule_1"] for r in rows} == {"A02": True, "A04": None, "A09": True}


@pytest.mark.parametrize(
    "text,matches",
    [
        ("20240229", True), ("2024-02-29", True), ("2024.02.29", True), ("2024-02", True), ("2024", True),
        ("20230229", None), ("2024-02-30", None), ("2024-13", None), ("2024-00-01", None), ("0000", None),
        ("2024-04-31", None), ("24-02-01", None), ("미정", None), ("", None), (None, None),
        ("2025-01-01", False), ("2020", False),
    ],
)
def test_dates(db, text, matches):
    db.execute("DELETE FROM achievements WHERE apply_no = 'A01' AND id <> 'R01'")
    db.execute("UPDATE achievements SET published_at = %s WHERE id = 'R01'", [text])
    rows = run(db, criteria(field("f", "인공지능"), preferred=[paper("p", 2)], as_of="2024-12-31"))
    assert next(r["rule_1"] for r in rows if r["apply_no"] == "A01") is matches


def test_missing_venue_is_unknown_but_unlisted_venue_is_not_top(db):
    db.execute("DELETE FROM achievements WHERE apply_no = 'A01' AND id <> 'R01'")
    for venue, verdict in [(None, None), ("  ", None), ("이름 없는 학회", False), (" neurips ", True)]:
        db.execute("UPDATE achievements SET venue = %s WHERE id = 'R01'", [venue])
        rows = run(db, criteria(field("f", "인공지능"), preferred=[paper("p")]))
        assert next(r["rule_1"] for r in rows if r["apply_no"] == "A01") is verdict


def test_values_are_never_part_of_the_sql(db):
    attack = "로봇' OR '1'='1"
    sql, params = build(criteria(field("f", attack)))
    assert attack not in sql and attack in params.values()
    assert run(db, criteria(field("f", attack))) == []


def test_leap_day_reference_date(db):
    assert isinstance(run(db, criteria(paper("p", 1), as_of=date(2024, 2, 29).isoformat())), list)


def test_career_sql_resolves_end_placeholder():
    sql, params = build(criteria(career("c")))
    assert "{end}" not in sql
    assert "ongoing_0" in params
    assert params["ongoing_0"] is False


@pytest.mark.parametrize(
    "periods,verdict",
    [
        ([("2019-01-01", "2023-12-31")], True),
        ([("2019-01-01", "2023-12-29")], False),  # 5 * 365일에서 하루 모자람
        ([("2018-01-01", "2023-12-31"), ("2019-01-01", "2020-12-31")], True),  # 긴 경력 안에 포함된 경력
        ([("2018-01-01", "2020-12-31"), ("2019-01-01", "2021-12-31")], False),  # 겹쳐서 4년
        ([("2024-01-01", "2035-12-31")], False),  # 기준일까지만 센다.
        ([("2027-01-01", "2035-12-31")], False),
        ([("2023-12-31", "2010-01-01")], None),  # 시작일이 종료일보다 늦음
        ([("2019-01-01", None)], None),
        ([("2015-01-01", "2022-12-31"), (None, None)], True),  # 이미 충족이라 나머지는 상관없음
    ],
)
def test_career_periods(db, periods, verdict):
    db.execute("DELETE FROM careers WHERE apply_no = 'A01'")
    for n, (start, end) in enumerate(periods):
        db.execute(
            "INSERT INTO careers (id, apply_no, workplace_code, started_at, ended_at) VALUES (%s, 'A01', 'P2', %s, %s)",
            [f"X{n}", start, end],
        )
    rows = run(db, criteria(field("f", "인공지능"), preferred=[career("c")]))
    assert next(r["rule_1"] for r in rows if r["apply_no"] == "A01") is verdict


def test_scie_is_independent_of_venue_and_other_indexes(db):
    scie = {**paper("index"), "field": "scie_first_author_count"}
    db.execute("UPDATE achievements SET venue = NULL WHERE id = 'J01'")
    db.execute("INSERT INTO code_labels VALUES ('achievement', 'SSCI', '논문')")
    db.execute("UPDATE achievements SET kind_code = 'SSCI' WHERE id = 'R01'")
    rows = run(db, criteria(scie, preferred=[paper("venue")]))
    first = next(row for row in rows if row["apply_no"] == "A01")
    assert [e["id"] for e in first["found_0"]] == ["J01"]
    assert [e["id"] for e in first["found_1"]] == ["R01"]
    assert split(run(db, criteria({**scie, "value": 2})))[0] == ["A03"]
