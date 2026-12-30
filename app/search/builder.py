"""확정된 조건을 매개변수화된 SQL 한 문장으로 바꾼다.

판정은 SQL의 참, 거짓, NULL을 그대로 쓴다. NULL은 값이 없거나 해석할 수 없는 "확인 불가"이고,
AND와 OR로 묶어도 SQL이 확인 불가를 올바르게 전파한다.
"""

from app.first_search.contracts import Criteria, Group, Rule

# 지원자의 논문별 판정 재료. 기간은 조건마다 달라 아래 PAPER_COUNT에서 비교한다.
# '2024'처럼 일부만 적힌 날짜는 가능한 첫날(first_day)과 마지막 날(last_day)로 바꾼다.
FIRST_AUTHOR_PAPERS = r"""
top_papers AS (
  SELECT a.apply_no, a.id, a.title,
         coalesce(lower(nullif(trim(a.doi), '')), a.id) AS paper_key,
         kind.label = '논문'
           AND author.label IN ('1저자', '공동1저자')
           AND CASE WHEN trim(a.venue) <> ''
                    THEN lower(trim(a.venue)) IN (SELECT t.alias FROM top_venues AS t) END AS qualifies,
         make_date(d.y, coalesce(d.m, 1), coalesce(d.d, 1)) AS first_day,
         CASE WHEN d.d IS NULL
              THEN (make_date(d.y, coalesce(d.m, 12), 1) + make_interval(months => 1))::date - 1
              ELSE make_date(d.y, d.m, d.d) END AS last_day
  FROM achievements AS a
  LEFT JOIN code_labels AS kind ON kind.kind = 'achievement' AND kind.code = a.kind_code
  LEFT JOIN code_labels AS author ON author.kind = 'author' AND author.code = a.author_code
  LEFT JOIN (
    SELECT p.id, p.y, p.m, p.d
    FROM (
      SELECT s.id, s.parts[1]::int AS y, s.parts[2]::int AS m, s.parts[3]::int AS d
      FROM (
        SELECT r.id, regexp_match(trim(r.published_at),
                 '^([0-9]{4})(?:[-.]?([0-9]{2})(?:[-.]?([0-9]{2}))?)?$') AS parts
        FROM achievements AS r
      ) AS s
    ) AS p
    WHERE p.y > 0
      AND coalesce(p.m, 1) BETWEEN 1 AND 12
      AND coalesce(p.d, 1) BETWEEN 1 AND CASE
        WHEN p.m IN (4, 6, 9, 11) THEN 30
        WHEN p.m = 2 AND (mod(p.y, 4) = 0 AND mod(p.y, 100) <> 0 OR mod(p.y, 400) = 0) THEN 29
        WHEN p.m = 2 THEN 28
        ELSE 31 END
  ) AS d ON d.id = a.id
)"""

# 같은 지원자가 같은 논문을 여러 번 등록했으면 한 편으로 센다.
PAPER_COUNT = """
{name} AS (
  SELECT g.apply_no,
         count(*) FILTER (WHERE g.ok) AS confirmed,
         count(*) FILTER (WHERE g.ok IS NULL) AS unknown,
         jsonb_agg(jsonb_build_object('id', g.id, 'title', g.title) ORDER BY g.id)
           FILTER (WHERE g.ok) AS papers
  FROM (
    SELECT j.apply_no,
           CASE WHEN bool_or(j.ok) THEN true
                WHEN bool_or(j.ok IS NULL) THEN NULL
                ELSE false END AS ok,
           min(j.id) FILTER (WHERE j.ok) AS id,
           (array_agg(j.title ORDER BY j.id) FILTER (WHERE j.ok))[1] AS title
    FROM (
      SELECT t.apply_no, t.paper_key, t.id, t.title,
             t.qualifies AND CASE
               WHEN t.first_day >= period.since AND t.last_day <= period.until THEN true
               WHEN t.last_day < period.since OR t.first_day > period.until THEN false
             END AS ok
      FROM top_papers AS t
      CROSS JOIN (
        SELECT (%(as_of)s::date - make_interval(years => %({years})s))::date AS since,
               %(as_of)s::date AS until
      ) AS period
    ) AS j
    GROUP BY j.apply_no, j.paper_key
  ) AS g
  GROUP BY g.apply_no
)"""


def build(criteria: Criteria) -> tuple[str, dict]:
    """지원서마다 한 행을 반환하는 SQL을 만든다. 조건을 확실히 못 맞춘 지원서는 빠진다.

    결과 컬럼: apply_no, research_field, verdict, 그리고 rule_ids() 순서대로
    rule_N(판정)과 papers_N(근거 논문, 논문 조건만).
    """
    params = {"as_of": criteria.as_of}
    ctes, joins, verdicts, columns = [], [], [], []
    names = {}
    for n, rule in enumerate(all_rules(criteria)):
        names[rule.id] = f"v.rule_{n}"
        columns.append(f"v.rule_{n}")
        params[f"value_{n}"] = rule.value
        if rule.field == "research_field":
            verdict = f"field.label = %(value_{n})s"
        elif rule.field == "top_first_author_count":
            params[f"years_{n}"] = rule.years
            ctes.append(PAPER_COUNT.replace("{name}", f"count_{n}").replace("{years}", f"years_{n}"))
            joins.append(f"LEFT JOIN count_{n} ON count_{n}.apply_no = p.apply_no")
            columns.append(f"count_{n}.papers AS papers_{n}")
            confirmed, unknown = (f"coalesce(count_{n}.{c}, 0)" for c in ("confirmed", "unknown"))
            verdict = (
                f"CASE WHEN {confirmed} >= %(value_{n})s THEN true "
                f"WHEN {confirmed} + {unknown} >= %(value_{n})s THEN NULL ELSE false END"
            )
        else:  # 판정 기준이 정해지지 않은 조건은 확인 불가로 둔다.
            del params[f"value_{n}"]
            verdict = "NULL::boolean"
        verdicts.append(f"{verdict} AS rule_{n}")

    with_clause = "WITH " + ",".join([FIRST_AUTHOR_PAPERS, *ctes]) if ctes else ""
    required = _combine(criteria.required, names)
    return (
        f"""{with_clause}
SELECT p.apply_no, field.label AS research_field, {required} AS verdict, {", ".join(columns)}
FROM applicants AS p
LEFT JOIN code_labels AS field ON field.kind = 'field' AND field.code = p.field_code
{" ".join(joins)}
CROSS JOIN LATERAL (SELECT {", ".join(verdicts)}) AS v
WHERE ({required}) IS NOT FALSE
ORDER BY p.apply_no""",
        params,
    )


def all_rules(criteria: Criteria) -> list[Rule]:
    return [*criteria.required.rules(), *criteria.preferred]


def _combine(group: Group, names: dict[str, str]) -> str:
    parts = [names[i.id] if isinstance(i, Rule) else _combine(i, names) for i in group.items]
    return "(" + f" {group.op.upper()} ".join(parts) + ")"
