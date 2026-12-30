import json
from datetime import date
from pathlib import Path

import pytest
from psycopg.rows import dict_row

from app.first_search.contracts import Criteria
from app.search.builder import build

EXPECTED = Path(__file__).parents[2] / "db" / "expected.json"
# 현재 조건 규격(contracts.Rule)에는 학위와 경력이 없어 분야와 논문 질문만 다룬다.
CASES = [
    case
    for case in json.loads(EXPECTED.read_text(encoding="utf-8"))
    if not case["criteria"]["degree"] and not case["criteria"]["career"]
]


def field(id, value):
    return {"id": id, "field": "research_field", "operator": "eq", "value": value}


def paper(id, years=2, count=1):
    return {"id": id, "field": "top_first_author_count", "operator": "gte", "value": count, "years": years}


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
    items.append(paper("p", want["paper"]["years"], want["paper"]["min_count"]))
    rows = run(db, criteria(*items, as_of=case["reference_date"]))

    assert split(rows) == (case["apply_nos"], case["unknown_apply_nos"])
    papers = f"papers_{len(items) - 1}"
    evidence = sorted(p["id"] for r in rows if r["verdict"] for p in r[papers])
    assert evidence == case["evidence"].get("achievements", [])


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
