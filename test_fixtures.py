"""손으로 정한 정답(expected.json)이 가상 데이터와 맞는지 확인한다.

앱의 SQL 조립 코드(C-03)와 같은 실수를 하지 않도록 판정을 파이썬으로 따로 구현했다.
판정값은 True(충족), False(미충족), None(확인 불가)이다.
"""

import calendar
import json
import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import pytest
from psycopg.rows import dict_row

CASES = json.loads((Path(__file__).parent / "db" / "expected.json").read_text(encoding="utf-8"))


def all_of(*values):
    if False in values:
        return False
    return None if None in values else True


def reach(confirmed, unknown, need):
    if confirmed >= need:
        return True
    return None if confirmed + unknown >= need else False


def one_of(value, wanted):
    return None if value is None else value in wanted


def span(text):
    """날짜 문자열이 뜻하는 기간. '2024'는 1월 1일부터 12월 31일까지다."""
    match = re.fullmatch(r"(\d{4})(?:[-.]?(\d{2})(?:[-.]?(\d{2}))?)?", text or "")
    if not match:
        return None
    year, month, day = (int(part) if part else None for part in match.groups())
    try:
        last = day or calendar.monthrange(year, month or 12)[1]
        return date(year, month or 1, day or 1), date(year, month or 12, last)
    except ValueError:
        return None


def within(text, start, end):
    period = span(text)
    if period is None:
        return None
    if start <= period[0] and period[1] <= end:
        return True
    return False if period[1] < start or period[0] > end else None


def judge_paper(rows, want, ref, labels, top_venues):
    kci = want.get("journal_index") == "KCI"
    assert want["first_author"] != kci and (kci or want.get("top_venue") or want.get("journal_index") == "SCIE")
    # 저자를 가리지 않는 논문 수는 N년 전 같은 날을 빼고 그다음 날부터 센다.
    start = ref.replace(year=ref.year - want["years"]) + timedelta(days=kci)
    papers = defaultdict(list)
    for row in rows:
        ok = all_of(
            one_of(labels.get(("achievement", row["kind_code"])), {"논문"}),
            kci or one_of(labels.get(("author", row["author_code"])), {"1저자", "공동1저자"}),
            one_of(labels.get(("index", row["kind_code"])), {"KCI"}) if kci
            else one_of(row["kind_code"], {"SCIE"}) if want.get("journal_index") == "SCIE"
            else one_of(row["venue"] and row["venue"].lower(), top_venues),
            within(row["published_at"], start, ref),
        )
        papers[(row["doi"] or row["id"]).lower()].append((ok, row["id"]))
    confirmed = [min(i for ok, i in group if ok) for group in papers.values() if any(ok for ok, _ in group)]
    unknown = sum(not any(ok for ok, _ in group) and None in [ok for ok, _ in group] for group in papers.values())
    return reach(len(confirmed), unknown, want["min_count"]), confirmed


def judge_degree(rows, want, ref, labels, _):
    results = [
        (
            all_of(
                one_of(labels.get(("level", row["level_code"])), {want["level"]}),
                one_of(row["major"], {want["major"]}),
                within(row["acquired_at"], date.min, ref),
            ),
            row["id"],
        )
        for row in rows
    ]
    confirmed = [i for ok, i in results if ok]
    return reach(len(confirmed), sum(ok is None for ok, _ in results), 1), confirmed


def judge_career(rows, want, ref, labels, _):
    days, confirmed, unknown = set(), [], False
    for row in rows:
        workplace = one_of(labels.get(("workplace", row["workplace_code"])), {want["workplace"]})
        start, end = span(row["started_at"]), span(row["ended_at"])
        if workplace is False:
            continue
        if workplace is None or start is None or end is None:
            unknown = True
            continue
        length = (min(end[1], ref) - start[0]).days + 1
        days |= {start[0] + timedelta(n) for n in range(length)}  # 겹치는 날은 한 번만 센다.
        confirmed.append(row["id"])
    if len(days) >= want["min_years"] * 365:
        return True, confirmed
    return (None if unknown else False), confirmed


JUDGES = {
    "paper": ("achievements", judge_paper),
    "degree": ("degrees", judge_degree),
    "career": ("careers", judge_career),
}


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_expected_answers(db, case):
    cur = db.cursor(row_factory=dict_row)
    labels = {(r["kind"], r["code"]): r["label"] for r in cur.execute("SELECT * FROM code_labels")}
    top_venues = {r["alias"] for r in cur.execute("SELECT alias FROM top_venues")}
    ref = date.fromisoformat(case["reference_date"])
    criteria = case["criteria"]

    matched, unknown, evidence = [], [], defaultdict(list)
    for person in cur.execute("SELECT * FROM applicants ORDER BY apply_no").fetchall():
        field = criteria["field"]
        verdicts = [field is None or one_of(labels.get(("field", person["field_code"])), {field})]
        group = criteria.get("group")
        verdicts.append(group is None or one_of(labels.get(("group", person["field_code"])), {group}))
        found = {}
        for key, (table, judge) in JUDGES.items():
            if criteria[key]:
                rows = cur.execute(f"SELECT * FROM {table} WHERE apply_no = %s", [person["apply_no"]]).fetchall()
                verdict, found[table] = judge(rows, criteria[key], ref, labels, top_venues)
                verdicts.append(verdict)
        verdict = all_of(*verdicts)
        if verdict:
            matched.append(person["apply_no"])
            for table, ids in found.items():
                evidence[table] += ids
        elif verdict is None:
            unknown.append(person["apply_no"])

    assert matched == case["apply_nos"]
    assert unknown == case["unknown_apply_nos"]
    assert {table: sorted(ids) for table, ids in evidence.items()} == case["evidence"]


def test_same_name_is_two_applications(db):
    rows = db.execute("SELECT apply_no FROM applicants WHERE name = '김민준' ORDER BY 1").fetchall()
    assert [row[0] for row in rows] == ["A01", "A02"]


def test_pgvector_is_available(db):
    assert db.execute("SELECT '[1,0]'::vector <=> '[1,0]'::vector").fetchone()[0] == 0
