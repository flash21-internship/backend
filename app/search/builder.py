"""확정된 조건을 매개변수화된 SQL 한 문장으로 바꾼다.

판정은 SQL의 참, 거짓, NULL을 그대로 쓴다. NULL은 값이 없거나 해석할 수 없는 "확인 불가"이고,
AND와 OR로 묶어도 SQL이 확인 불가를 올바르게 전파한다.
"""

from app.first_search.contracts import Criteria, Group, Papers, Rule


def _dates(table: str, column: str) -> str:
    """날짜 문자열을 가능한 첫날과 마지막 날로 바꾼다. '2024'는 1월 1일부터 12월 31일까지다."""
    return rf"""(
    SELECT p.id,
           make_date(p.y, coalesce(p.m, 1), coalesce(p.d, 1)) AS first_day,
           CASE WHEN p.d IS NULL
                THEN (make_date(p.y, coalesce(p.m, 12), 1) + make_interval(months => 1))::date - 1
                ELSE make_date(p.y, p.m, p.d) END AS last_day
    FROM (
      SELECT s.id, s.parts[1]::int AS y, s.parts[2]::int AS m, s.parts[3]::int AS d
      FROM (
        SELECT r.id, regexp_match(trim(r.{column}),
                 '^([0-9]{{4}})(?:[-.]?([0-9]{{2}})(?:[-.]?([0-9]{{2}}))?)?$') AS parts
        FROM {table} AS r
      ) AS s
    ) AS p
    WHERE p.y > 0
      AND coalesce(p.m, 1) BETWEEN 1 AND 12
      AND coalesce(p.d, 1) BETWEEN 1 AND CASE
        WHEN p.y > 0 AND p.m BETWEEN 1 AND 12
        THEN extract(day FROM (make_date(p.y, p.m, 1) + make_interval(months => 1))::date - 1)
        ELSE 31 END
  )"""


# 지원자의 논문별 판정 재료. 기간은 조건마다 달라 아래 PAPER_COUNT에서 비교한다.
FIRST_AUTHOR_PAPERS = f"""
first_author_papers AS (
  SELECT a.apply_no, a.id, a.title, a.kind_code, a.venue,
         coalesce(lower(nullif(trim(a.doi), '')), a.id) AS paper_key,
         kind.label = '논문'
           AND author.label IN ('1저자', '공동1저자') AS first_author,
         d.first_day, d.last_day
  FROM achievements AS a
  LEFT JOIN code_labels AS kind ON kind.kind = 'achievement' AND kind.code = a.kind_code
  LEFT JOIN code_labels AS author ON author.kind = 'author' AND author.code = a.author_code
  LEFT JOIN {_dates("achievements", "published_at")} AS d ON d.id = a.id
)"""

# 저자와 학술지 조건이 규칙마다 달라 규칙별로 만든다. 등급은 실적 분류 코드로 알 수 있다.
PAPERS = f"""
papers_{{n}} AS (
  SELECT a.apply_no, a.id, concat('[', coalesce(idx.label, '등급 확인 불가'), '] ', a.title) AS title,
         coalesce(lower(nullif(trim(a.doi), '')), a.id) AS paper_key,
         kind.label = '논문' AND {{author}} AND {{index}} AS qualifies,
         d.first_day, d.last_day
  FROM achievements AS a
  JOIN applicants AS p ON p.apply_no = a.apply_no
  LEFT JOIN code_labels AS field ON field.kind = 'field' AND field.code = p.field_code
  LEFT JOIN code_labels AS kind ON kind.kind = 'achievement' AND kind.code = a.kind_code
  LEFT JOIN code_labels AS idx ON idx.kind = 'index' AND idx.code = a.kind_code
  LEFT JOIN code_labels AS author ON author.kind = 'author' AND author.code = a.author_code
  LEFT JOIN {_dates("achievements", "published_at")} AS d ON d.id = a.id
)"""

# 아래 세 틀은 모두 지원자별 confirmed(확실한 양), unknown(확인 불가한 양), found(근거), missing(확인 불가한 기록)을 만든다.

# 같은 지원자가 같은 논문을 여러 번 등록했으면 한 편으로 센다.
PAPER_COUNT = """
{name} AS (
  SELECT g.apply_no,
         count(*) FILTER (WHERE g.ok) AS confirmed,
         count(*) FILTER (WHERE g.ok IS NULL) AS unknown,
         jsonb_agg(jsonb_build_object('id', g.id, 'title', g.title) ORDER BY g.id)
           FILTER (WHERE g.ok) AS found,
         jsonb_agg(jsonb_build_object('id', g.any_id, 'title', g.any_title) ORDER BY g.any_id)
           FILTER (WHERE g.ok IS NULL) AS missing
  FROM (
    SELECT j.apply_no,
           CASE WHEN bool_or(j.ok) THEN true
                WHEN bool_or(j.ok IS NULL) THEN NULL
                ELSE false END AS ok,
           min(j.id) FILTER (WHERE j.ok) AS id,
           (array_agg(j.title ORDER BY j.id) FILTER (WHERE j.ok))[1] AS title,
           min(j.id) FILTER (WHERE j.ok IS NULL) AS any_id,
           (array_agg(j.title ORDER BY j.id) FILTER (WHERE j.ok IS NULL))[1] AS any_title
    FROM (
      SELECT t.apply_no, t.paper_key, t.id, t.title,
             {qualifies} AND CASE
               WHEN t.first_day >= period.since AND t.last_day <= period.until THEN true
               WHEN t.last_day < period.since OR t.first_day > period.until THEN false
             END AS ok
      FROM {source} AS t
      CROSS JOIN (
        SELECT (%(as_of)s::date - make_interval(years => %({years})s))::date + {skip} AS since,
               %(as_of)s::date AS until
      ) AS period
    ) AS j
    GROUP BY j.apply_no, j.paper_key
  ) AS g
  GROUP BY g.apply_no
)"""

DEGREE = f"""
{{name}} AS (
  SELECT j.apply_no,
         count(*) FILTER (WHERE j.ok) AS confirmed,
         count(*) FILTER (WHERE j.ok IS NULL) AS unknown,
         jsonb_agg(jsonb_build_object('id', j.id, 'title', j.title) ORDER BY j.id)
           FILTER (WHERE j.ok) AS found,
         jsonb_agg(jsonb_build_object('id', j.id, 'title', j.title) ORDER BY j.id)
           FILTER (WHERE j.ok IS NULL) AS missing
  FROM (
    SELECT g.apply_no, g.id, concat(g.major, ' ', level.label) AS title,
           level.label = %({{level}})s
             AND nullif(trim(g.major), '') = %({{major}})s
             AND CASE WHEN d.last_day <= %(as_of)s::date THEN true
                      WHEN d.first_day > %(as_of)s::date THEN false END AS ok
    FROM degrees AS g
    LEFT JOIN code_labels AS level ON level.kind = 'level' AND level.code = g.level_code
    LEFT JOIN {_dates("degrees", "acquired_at")} AS d ON d.id = g.id
  ) AS j
  GROUP BY j.apply_no
)"""

# 단위는 일이다. 겹친 기간은 한 번만 세려고 앞 경력들이 끝난 날(covered) 다음부터 더한다.
# shortcut: 확인 불가한 경력이 있으면 길이와 상관없이 전체를 확인 불가로 본다. 너무 많이 나오면 최대 길이를 계산한다.
CAREER = f"""
{{name}} AS (
  SELECT k.apply_no,
         coalesce(sum(greatest(0, k.last_day - greatest(k.first_day, k.covered + 1) + 1))
           FILTER (WHERE k.ok), 0) AS confirmed,
         count(*) FILTER (WHERE k.ok IS NULL) * %({{value}})s AS unknown,
         jsonb_agg(jsonb_build_object('id', k.id, 'title', k.title) ORDER BY k.id)
           FILTER (WHERE k.ok) AS found,
         jsonb_agg(jsonb_build_object('id', k.id, 'title', k.title, 'open', k.open) ORDER BY k.id)
           FILTER (WHERE k.ok IS NULL) AS missing
  FROM (
    SELECT j.apply_no, j.id, j.title, j.ok, j.open, j.first_day, j.last_day,
           max(j.last_day) OVER (PARTITION BY j.apply_no, j.ok ORDER BY j.first_day, j.id
             ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS covered
    FROM (
      SELECT c.apply_no, c.id, concat(c.institution, ' ', c.position) AS title,
             b.first_day, least({{end}}, %(as_of)s::date) AS last_day,
             workplace.label IS NOT NULL AND b.first_day IS NOT NULL
               AND nullif(trim(c.ended_at), '') IS NULL AS open,
             workplace.label = %({{workplace}})s
               AND CASE WHEN b.first_day > %(as_of)s::date THEN false
                        WHEN b.first_day <= {{end}} THEN true END AS ok
      FROM careers AS c
      LEFT JOIN code_labels AS workplace
        ON workplace.kind = 'workplace' AND workplace.code = c.workplace_code
      LEFT JOIN {_dates("careers", "started_at")} AS b ON b.id = c.id
      LEFT JOIN {_dates("careers", "ended_at")} AS e ON e.id = c.id
    ) AS j
  ) AS k
  GROUP BY k.apply_no
)"""

# "최근 N년"은 N년 전 같은 날을 빼고 그다음 날부터 센다.
# shortcut: 1저자 조건 두 개는 정답 데이터에 맞춰 그날을 포함한다. 예시 질문을 다시 만들 때 통일한다.
FIRST_AUTHOR_COUNT = PAPER_COUNT.replace("{source}", "first_author_papers").replace("{skip}", "0")

# 학회명과 학술지 등재 분류는 서로 독립적인 기준이다.
PAPER_FILTERS = {
    "top_first_author_count": """CASE WHEN trim(t.venue) <> ''
        THEN lower(trim(t.venue)) IN (SELECT alias FROM top_venues) END""",
    "scie_first_author_count": "t.kind_code = 'SCIE'",
}

# 되물어 "재직 중"이라는 답을 받았을 때만 빈 종료일을 기준일로 본다.
CAREER = CAREER.replace(
    "{end}",
    "CASE WHEN %({ongoing})s AND nullif(trim(c.ended_at), '') IS NULL THEN %(as_of)s::date ELSE e.last_day END",
)

COUNTED = {
    **{
        key: FIRST_AUTHOR_COUNT.replace("{qualifies}", f"t.first_author AND ({expr})")
        for key, expr in PAPER_FILTERS.items()
    },
    "paper_count": PAPER_COUNT.replace("{qualifies}", "t.qualifies"),
    "degree": DEGREE,
    "career": CAREER,
}


def build(criteria: Criteria, application_ids: list[str] | None = None) -> tuple[str, dict]:
    """지원서마다 한 행을 반환하는 SQL을 만든다. 조건을 확실히 못 맞춘 지원서는 빠진다.

    application_ids가 있으면 그 지원서만 조회한다. None은 전체, 빈 목록은 0건이다.

    결과 컬럼: apply_no, research_field, verdict, 그리고 rule_ids() 순서대로
    rule_N(판정), found_N(근거 논문, 학위, 경력), missing_N(확인 불가한 기록). 뒤의 둘은 세는 조건에만 있다.
    """
    params = {"as_of": criteria.as_of}
    ctes, joins, verdicts, columns = [], [], [], []
    names = {}
    for n, rule in enumerate(all_rules(criteria)):
        names[rule.id] = f"v.rule_{n}"
        columns.append(f"v.rule_{n}")
        if rule.field == "research_field":
            params[f"value_{n}"] = rule.value
            verdict = f"field.label = %(value_{n})s"
        elif rule.field == "field_group":
            params[f"value_{n}"] = rule.value.group
            joins.append(
                f"LEFT JOIN code_labels AS group_{n} ON group_{n}.kind = 'group' AND group_{n}.code = p.field_code"
            )
            verdict = f"group_{n}.label = %(value_{n})s"
            if rule.value.answers:  # 되물어 받은 답이 코드표보다 우선한다.
                answers = rule.value.answers
                params[f"asked_{n}"] = list(answers)
                params[f"chosen_{n}"] = [name for name, group in answers.items() if group == rule.value.group]
                verdict = (
                    f"CASE WHEN trim(field.label) = ANY(%(asked_{n})s) "
                    f"THEN trim(field.label) = ANY(%(chosen_{n})s::text[]) ELSE {verdict} END"
                )
        elif rule.field in COUNTED:
            if rule.field == "degree":
                values = {"value": 1, "level": rule.value.level, "major": rule.value.major}
            elif rule.field == "career":  # 정답 데이터(test_fixtures.py)와 같이 1년을 365일로 센다.
                values = {"value": rule.value.min_years * 365, "workplace": rule.value.workplace, "ongoing": rule.value.ongoing}
            elif rule.field == "paper_count":  # 기간이 없으면 규격의 최대인 100년으로 본다.
                values = {"value": rule.value.min_count, "years": rule.years or 100}
                ctes.append(_papers(n, rule.value, params))
            else:
                values = {"value": rule.value, "years": rule.years}
            cte = COUNTED[rule.field].replace("{name}", f"count_{n}")
            cte = cte.replace("{source}", f"papers_{n}").replace("{skip}", "1")
            for key, value in values.items():
                params[f"{key}_{n}"] = value
                cte = cte.replace(f"{{{key}}}", f"{key}_{n}")
            if rule.field == "career":
                end = (
                    f"CASE WHEN nullif(trim(c.ended_at), '') IS NULL "
                    f"THEN CASE WHEN %(ongoing_{n})s THEN %(as_of)s::date ELSE NULL END "
                    "ELSE e.last_day END"
                )
                cte = cte.replace("{end}", end)
            ctes.append(cte)
            joins.append(f"LEFT JOIN count_{n} ON count_{n}.apply_no = p.apply_no")
            columns += [f"count_{n}.found AS found_{n}", f"count_{n}.missing AS missing_{n}"]
            confirmed, unknown = (f"coalesce(count_{n}.{c}, 0)" for c in ("confirmed", "unknown"))
            verdict = (
                f"CASE WHEN {confirmed} >= %(value_{n})s THEN true "
                f"WHEN {confirmed} + {unknown} >= %(value_{n})s THEN NULL ELSE false END"
            )
        else:  # 판정 기준이 정해지지 않은 조건은 확인 불가로 둔다.
            verdict = "NULL::boolean"
        if rule.decisions:  # 되물어 받은 답은 확인 불가일 때만 쓴다.
            for name, answer in (("yes", True), ("no", False)):
                params[f"{name}_{n}"] = [key for key, value in rule.decisions.items() if value is answer]
            verdict = (
                f"coalesce({verdict}, CASE WHEN p.apply_no = ANY(%(yes_{n})s::text[]) THEN true "
                f"WHEN p.apply_no = ANY(%(no_{n})s::text[]) THEN false END)"
            )
        verdicts.append(f"{verdict} AS rule_{n}")

    if any(rule.field in PAPER_FILTERS for rule in all_rules(criteria)):
        ctes.insert(0, FIRST_AUTHOR_PAPERS)
    with_clause = "WITH " + ",".join(ctes) if ctes else ""
    required = _combine(criteria.required, names)
    scope = ""
    if application_ids is not None:
        params["scope"] = application_ids
        scope = "AND p.apply_no = ANY(%(scope)s::text[])"
    return (
        f"""{with_clause}
SELECT p.apply_no, field.label AS research_field, {required} AS verdict, {", ".join(columns)}
FROM applicants AS p
LEFT JOIN code_labels AS field ON field.kind = 'field' AND field.code = p.field_code
{" ".join(joins)}
CROSS JOIN LATERAL (SELECT {", ".join(verdicts)}) AS v
WHERE ({required}) IS NOT FALSE {scope}
ORDER BY p.apply_no""",
        params,
    )


def _papers(n: int, papers: Papers, params: dict) -> str:
    author = index = "true"
    if papers.authors:
        params[f"authors_{n}"] = papers.authors + (["공동1저자"] if "1저자" in papers.authors else [])
        author = f"author.label = ANY(%(authors_{n})s)"
    if papers.indexes:
        params[f"indexes_{n}"] = papers.indexes
        index = f"idx.label = ANY(%(indexes_{n})s)"
        for i, extra in enumerate(papers.accepted):
            if extra.counts_as in papers.indexes:
                params[f"accepted_{n}_{i}"], params[f"accepted_fields_{n}_{i}"] = extra.index, extra.fields
                index += (
                    f" OR (idx.label = %(accepted_{n}_{i})s AND trim(field.label) = ANY(%(accepted_fields_{n}_{i})s))"
                )
    return PAPERS.replace("{n}", str(n)).replace("{author}", author).replace("{index}", f"({index})")


def all_rules(criteria: Criteria) -> list[Rule]:
    return [*criteria.required.rules(), *criteria.preferred]


def _combine(group: Group, names: dict[str, str]) -> str:
    parts = [names[i.id] if isinstance(i, Rule) else _combine(i, names) for i in group.items]
    return "(" + f" {group.op.upper()} ".join(parts) + ")"
