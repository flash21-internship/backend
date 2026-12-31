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
    if group := want.get("group"):
        items.append({"id": "g", "field": "field_group", "operator": "eq", "value": {"group": group}})
    tables = {}
    if want["paper"]:
        tables[len(items)] = "achievements"
        rule = paper("p", want["paper"]["years"], want["paper"]["min_count"])
        if want["paper"].get("journal_index") == "SCIE":
            rule["field"] = "scie_first_author_count"
        elif want["paper"].get("journal_index") == "KCI":
            rule |= {"field": "paper_count", "value": {"min_count": want["paper"]["min_count"], "indexes": ["KCI"]}}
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


LEAD = ["1저자", "교신저자"]


def accept(index, counts_as, *fields):
    return {"fields": list(fields), "index": index, "counts_as": counts_as}


def papers(count=1, years=None, authors=(), indexes=(), accepted=()):
    value = {"min_count": count, "authors": list(authors), "indexes": list(indexes), "accepted": list(accepted)}
    return {"id": "n", "field": "paper_count", "operator": "gte", "value": value, "years": years}


@pytest.fixture
def journal(db):
    """A01에게 논문 한 편만 남기고, 모집 분야와 그 논문의 등급, 저자, 게재일을 바꿔 가며 판정한다."""
    db.execute("DELETE FROM achievements WHERE apply_no = 'A01' AND id <> 'R01'")
    db.execute("INSERT INTO code_labels VALUES ('author', 'W4', '교신저자')")
    for label in ("SCIE", "SSCI", "A&HCI", "SCOPUS", "KCI", "기타"):
        db.execute("INSERT INTO code_labels VALUES ('achievement', %s, '논문'), ('index', %s, %s)"
                   " ON CONFLICT DO NOTHING", [label] * 3)

    def judge(rule, field="인공지능", index="SCIE", author="W1", date="2025-12-05"):
        db.execute("UPDATE code_labels SET label = %s WHERE kind = 'field' AND code = 'F1'", [field])
        db.execute(
            "UPDATE achievements SET kind_code = %s, author_code = %s, published_at = %s WHERE id = 'R01'",
            [index, author, date],
        )
        wanted = criteria(degree("d"), preferred=[rule])
        return next(r["rule_1"] for r in run(db, wanted) if r["apply_no"] == "A01")

    return judge


@pytest.mark.parametrize(
    "field,actual,asked,verdict",
    [
        ("인공지능", "SCIE", "SCIE", True),
        ("인공지능", "SSCI", "SCIE", False),  # 답하지 않은 분야에는 인정하지 않는다.
        ("경영", "SCOPUS", "KCI", True),
        ("경영", "SSCI", "SCIE", False),
        ("컴퓨터", "SSCI", "SCIE", True),
        ("컴퓨터", "A&HCI", "SCIE", True),
        ("컴퓨터", "SCOPUS", "SCIE", False),
        ("컴퓨터", "SCIE", "SSCI", False),  # 반대로는 인정하지 않는다.
        ("인공지능", "K1", "SCIE", None),  # 등급을 알 수 없는 논문
        ("인공지능", "K2", "SCIE", False),  # 특허
    ],
)
def test_user_chooses_which_fields_accept_other_indexes(journal, field, actual, asked, verdict):
    extra = [accept("SCOPUS", "KCI", "경영"), accept("SSCI", "SCIE", "컴퓨터"), accept("A&HCI", "SCIE", "컴퓨터")]
    assert journal(papers(indexes=[asked], accepted=extra), field=field, index=actual) is verdict


@pytest.mark.parametrize("field", ["경영정보", "컴퓨터공학 및 컴퓨터과학", "바이오신약 또는 AI신약"])
def test_nothing_from_a_notice_is_built_in(journal, field):
    assert journal(papers(indexes=["SCIE"]), field=field, index="SSCI") is False
    assert journal(papers(indexes=["KCI"]), field=field, index="SCOPUS") is False


def test_unknown_field_matters_only_for_the_exceptions(db, journal):
    db.execute("UPDATE applicants SET field_code = NULL WHERE apply_no = 'A01'")
    rule = papers(indexes=["SCIE"], accepted=[accept("SSCI", "SCIE", "컴퓨터")])
    assert journal(rule, index="SCIE") is True
    assert journal(rule, index="SSCI") is None
    assert journal(rule, index="KCI") is False


@pytest.mark.parametrize("author,verdict", [("W1", True), ("W2", True), ("W4", True), ("W3", False), (None, None)])
def test_lead_author_is_first_or_corresponding(journal, author, verdict):
    assert journal(papers(authors=LEAD), author=author) is verdict


@pytest.mark.parametrize(
    "date,years,verdict",
    [
        ("2023-01-01", 4, True), ("2022-12-31", 4, False), ("2022-12", 4, False), ("2022", 4, False),
        ("2023", 4, True), ("2027-01-01", 4, False), (None, 4, None),
        ("1990-01-01", None, True), ("2027-01-01", None, False),
    ],
)
def test_period_starts_the_day_after(journal, date, years, verdict):
    assert journal(papers(years=years), date=date) is verdict


def test_paper_rules_do_not_share_conditions(db, journal):
    journal(papers(), index="SSCI")
    both = criteria({**papers(indexes=["SCIE"]), "id": "a"}, {**papers(indexes=["SSCI"]), "id": "b"}, op="or")
    row = next(r for r in run(db, both) if r["apply_no"] == "A01")
    assert (row["rule_0"], row["rule_1"]) == (False, True)
    assert row["found_1"] == [{"id": "R01", "title": "[SSCI] 가상 논문 1"}]


def group(id, name, **answers):
    return {"id": id, "field": "field_group", "operator": "eq", "value": {"group": name, "answers": answers}}


def test_field_group_and_answers(db):
    db.execute("DELETE FROM code_labels WHERE kind = 'group'")
    db.execute("INSERT INTO code_labels VALUES ('group', 'F1', '이공')")  # 인공지능만 계열을 안다.
    assert split(run(db, criteria(group("g", "이공")))) == (
        ["A01", "A03", "A05", "A06", "A07", "A10"], ["A02", "A04", "A08", "A09"]
    )
    assert split(run(db, criteria(group("g", "이공", 로봇="이공")))) == (
        ["A01", "A02", "A03", "A04", "A05", "A06", "A07", "A09", "A10"], ["A08"]
    )
    # 답이 코드표보다 우선한다.
    assert split(run(db, criteria(group("g", "이공", 로봇="인문", 인공지능="인문")))) == ([], ["A08"])


@pytest.mark.parametrize(
    "name,indexes,verdict",
    [
        ("이공", ["SCIE", "SCIE"], True), ("이공", ["SCIE", "SSCI"], False), ("인문", ["SSCI"], True),
        ("인문", ["KCI", "KCI"], False), ("인문", ["KCI", "KCI", "KCI"], True), ("인문", ["KCI", "KCI", "K1"], None),
        (None, ["SCIE", "SCIE"], None), (None, ["KCI"], False),  # 어느 계열이어도 미달이면 되물을 필요가 없다.
    ],
)
def test_conditions_per_group_are_combined_from_rules(db, journal, name, indexes, verdict):
    """계열마다 다른 자격도 사용자가 말한 조건의 조합만으로 표현한다."""
    journal(papers())
    db.execute("DELETE FROM code_labels WHERE kind = 'group'")
    if name:
        db.execute("INSERT INTO code_labels VALUES ('group', 'F1', %s)", [name])
    db.execute("DELETE FROM achievements")
    for n, index in enumerate(indexes):
        db.execute(
            "INSERT INTO achievements (id, apply_no, kind_code, title, author_code, published_at)"
            " VALUES (%s, 'A01', %s, '논문', 'W1', '2025-01-01')", [f"X{n}", index]
        )

    def rule(id, *args):
        return {**papers(*args), "id": id}

    either = {"op": "or", "items": [rule("a", 1, 4, LEAD, ["A&HCI", "SSCI", "SCIE"]), rule("b", 3, 4, LEAD, ["KCI"])]}
    humanities = {"op": "and", "items": [group("h", "인문"), either]}
    science = {"op": "and", "items": [group("s", "이공"), rule("c", 2, 4, LEAD, ["SCIE"])]}
    met, unknown = split(run(db, criteria(humanities, science, op="or")))
    assert ("A01" in met or (None if "A01" in unknown else False)) is verdict
