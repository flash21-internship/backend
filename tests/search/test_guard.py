import pytest

from app.first_search.contracts import Criteria, SearchRejected
from app.search.builder import build
from app.search.guard import check


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT apply_no FROM applicants",
        "SELECT * FROM Applicants AS a WHERE a.field_code = 'F1' ORDER BY a.apply_no LIMIT 5;",
        "WITH recent AS (SELECT apply_no FROM achievements WHERE published_at LIKE '2025%') SELECT * FROM recent",
        "SELECT apply_no FROM degrees UNION SELECT apply_no FROM careers",
        "SELECT a.apply_no, (SELECT count(*) FROM achievements r WHERE r.apply_no = a.apply_no) FROM applicants a",
        "SELECT field_code, count(*) FROM applicants GROUP BY field_code HAVING count(*) > 1",
        "SELECT row_number() OVER (ORDER BY apply_no), upper(name) FROM applicants",
        "SELECT string_agg(DISTINCT university, ', ') FROM degrees WHERE major ILIKE '%컴퓨터%'",
        "SELECT round(avg(extract(year FROM current_date) - left(acquired_at, 4)::int), 1) FROM degrees",
        "SELECT CASE WHEN count(*) > 1 AND bool_or(doi IS NULL) THEN 1 ELSE 0 END FROM achievements",
        "SELECT 'DROP TABLE applicants; --' AS text FROM applicants",
    ],
)
def test_allows_reads(db, sql):
    db.execute(check(sql))


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "   ;  ",
        "이서연 교수 찾아줘",
        "SELECT FROM WHERE",
        # 여러 문장과 쓰기
        "SELECT 1; DELETE FROM applicants",
        "DELETE FROM applicants",
        "UPDATE applicants SET name = 'x'",
        "INSERT INTO applicants VALUES ('X')",
        "DROP TABLE applicants",
        "TRUNCATE applicants",
        "CREATE TABLE x AS SELECT * FROM applicants",
        "SELECT * INTO copied FROM applicants",
        "WITH gone AS (DELETE FROM applicants RETURNING *) SELECT * FROM gone",
        "SELECT * FROM applicants FOR UPDATE",
        "COPY applicants TO '/tmp/x'",
        "COPY (SELECT * FROM applicants) TO PROGRAM 'sh'",
        "SET default_transaction_read_only = off",
        "EXPLAIN ANALYZE DELETE FROM applicants",
        "DO $$ BEGIN DELETE FROM applicants; END $$",
        "CALL something()",
        # 스키마 지정과 허용하지 않은 테이블
        "SELECT * FROM public.applicants",
        "SELECT * FROM app.users",
        "SELECT * FROM users",
        "SELECT * FROM pg_authid",
        "SELECT * FROM information_schema.tables",
        'SELECT * FROM "Applicants"',
        "SELECT * FROM applicants WHERE apply_no IN (SELECT id::text FROM users)",
        "SELECT (SELECT max(id::text) FROM users) FROM applicants",
        "TABLE pg_authid",
        # CTE 이름으로 실제 테이블을 숨기기
        "WITH pg_authid AS (SELECT * FROM pg_authid) SELECT * FROM pg_authid",
        "WITH applicants AS (SELECT 1 AS apply_no) SELECT * FROM applicants",
        "SELECT * FROM pg_user, (WITH pg_user AS (SELECT 1) SELECT * FROM pg_user) AS x",
        # 위험한 함수
        "SELECT pg_sleep(10)",
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT pg_catalog.pg_sleep(10)",
        "SELECT set_config('statement_timeout', '0', false)",
        "SELECT current_setting('data_directory')",
        "SELECT query_to_xml('SELECT * FROM users', true, true, '')",
        "SELECT * FROM pg_ls_dir('/')",
        "SELECT * FROM applicants, LATERAL pg_ls_dir('/')",
        "SELECT lo_import('/etc/passwd')",
        "SELECT dblink('host=x', 'SELECT 1')",
        "SELECT nextval('s')",
        "SELECT 'pg_authid'::regclass",
        "SELECT 'x'::custom_type",
        "SELECT current_user",
        "SELECT version()",
        "SELECT repeat('x', 1000000000)",
        "SELECT * FROM generate_series(1, 1000000000)",
    ],
)
def test_rejects(sql):
    with pytest.raises(SearchRejected):
        check(sql)


def test_built_sql_passes_and_keeps_its_meaning(db):
    paper = {"id": "p", "field": "top_first_author_count", "operator": "gte", "value": 1, "years": 2}
    field = {"id": "f", "field": "research_field", "operator": "eq", "value": "로봇"}
    criteria = Criteria.model_validate(
        {"as_of": "2026-12-31", "required": {"op": "or", "items": [paper, field]}, "preferred": [{**paper, "id": "q", "years": 3}]}
    )
    sql, params = build(criteria)
    assert db.execute(check(sql), params).fetchall() == db.execute(sql, params).fetchall() != []
