import json

import pytest

from conftest import DB_DIR

CASES = json.loads((DB_DIR / "expected.json").read_text(encoding="utf-8"))

# 손으로 정한 정답을 대조하는 기준 SQL. 앱의 SQL 조립 코드(C-03)와 공유하지 않는다.
# 조건마다 참, 거짓, NULL(확인 불가)을 구분하고 같은 DOI는 한 편으로 센다.
REFERENCE_SQL = """
WITH judged AS (
  SELECT a.professor_id,
         coalesce(lower(pa.doi), 'id:' || pa.id) AS paper_key,
         min(pa.id) AS paper_id,
         bool_or(v.is_top
           AND (a.author_order = 1 OR a.is_co_first)
           AND pa.published_at BETWEEN %(ref)s::date - make_interval(years => %(years)s)
                                   AND %(ref)s::date) AS ok
  FROM authorships a
  JOIN professors p ON p.id = a.professor_id
  JOIN papers pa ON pa.id = a.paper_id
  LEFT JOIN venues v ON v.id = pa.venue_id
  WHERE %(field)s::text IS NULL OR p.field = %(field)s
  GROUP BY 1, 2
)
SELECT professor_id,
       count(*) FILTER (WHERE ok) AS confirmed,
       count(*) FILTER (WHERE ok IS NULL) AS unknown,
       array_agg(paper_id) FILTER (WHERE ok) AS paper_ids
FROM judged GROUP BY professor_id
"""


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_expected_answers(db, case):
    paper = case["criteria"]["paper"]
    # 기준 SQL은 아래 두 조건이 켜진 질문만 다룬다.
    assert paper["first_author"] and paper["top_venue"]
    rows = db.execute(
        REFERENCE_SQL,
        {"ref": case["reference_date"], "years": paper["years"], "field": case["criteria"]["field"]},
    ).fetchall()

    need = paper["min_count"]
    matched = [row for row in rows if row[1] >= need]
    assert sorted(row[0] for row in matched) == case["professor_ids"]
    assert sorted({pid for row in matched for pid in row[3]}) == case["paper_ids"]
    assert sorted(row[0] for row in rows if row[1] < need <= row[1] + row[2]) == case["unknown_professor_ids"]


def test_same_name_is_two_people(db):
    rows = db.execute("SELECT id, orcid FROM professors WHERE name = '김민준' ORDER BY id").fetchall()
    assert [row[0] for row in rows] == [1, 2]
    assert rows[0][1] != rows[1][1]


def test_pgvector_is_available(db):
    assert db.execute("SELECT '[1,0]'::vector <=> '[1,0]'::vector").fetchone()[0] == 0
