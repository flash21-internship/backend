import json
from datetime import date
from pathlib import Path

import pytest

from app.first_search.contracts import Criteria
from app.first_search.fixtures import FIELDS, REFERENCES
from app.first_search.mocks import MockAI, MockSearch, UnsupportedExample

DB = Path(__file__).resolve().parents[2] / "db"
CASES = json.loads((DB / "expected.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_c_fixtures(case):
    raw = MockAI().extract(case["question"], date.fromisoformat(case["reference_date"]))
    criteria = Criteria.model_validate(raw)
    for rule in criteria.required.rules():
        rule.id = "edited-" + rule.id
    matches = MockSearch().search(criteria)
    assert [r.application_id for r in matches.items] == case["apply_nos"]
    assert (
        sorted({u.application_id for u in matches.unverifiable})
        == case["unknown_apply_nos"]
    )
    if case["id"] == "paper-2y-and-cs-phd":
        assert [(u.application_id, u.criterion_id) for u in matches.unverifiable] == [
            (ref, rule) for ref in ("A05", "A10") for rule in ("edited-k1", "edited-k2")
        ]
    fields = {r.id: r.field for r in criteria.required.rules()}
    assert all(u.criterion_id in fields for u in matches.unverifiable)
    evidence = [e for row in matches.items for e in row.evidence]
    assert sorted(e.id for e in evidence) == sorted(
        ref for refs in case["evidence"].values() for ref in refs
    )
    for item in evidence:
        assert (
            fields[item.criterion_id]
            == {
                "paper": {
                    "scie": "scie_first_author_count",
                    "kci": "paper_count",
                }.get(case["id"].split("-")[0], "top_first_author_count"),
                "degree": "degree",
                "career": "career",
            }[item.type]
        )
    criteria.as_of = date(2023, 12, 31)
    with pytest.raises(UnsupportedExample):
        MockSearch().search(criteria)


def test_seed_ownership(database):
    # The B workflow runs vanilla PostgreSQL. Only the relational tables are needed.
    schema = (DB / "schema.sql").read_text(encoding="utf-8")
    database.execute(schema.replace("CREATE EXTENSION IF NOT EXISTS vector;", ""))
    database.execute((DB / "seed.sql").read_text(encoding="utf-8"))
    rows = database.execute("""
        SELECT id, apply_no, title FROM achievements
        UNION ALL SELECT id, apply_no, major || ' ' || label FROM degrees
          JOIN code_labels ON kind = 'level' AND code = level_code
        UNION ALL SELECT id, apply_no, institution || ' ' || position FROM careers
    """).fetchall()
    assert {
        key: (owner, title) for key, owner, title in rows if key in REFERENCES
    } == REFERENCES
    assert (
        dict(
            database.execute("""
        SELECT label, array_agg(apply_no ORDER BY apply_no) FROM applicants
        JOIN code_labels ON kind = 'field' AND code = field_code GROUP BY label
    """).fetchall()
        )
        == FIELDS
    )
