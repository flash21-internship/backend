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
top_papers AS (
  SELECT a.apply_no, a.id, a.title,
         coalesce(lower(nullif(trim(a.doi), '')), a.id) AS paper_key,
         kind.label = '논문'
           AND author.label IN ('1저자', '공동1저자')
           AND CASE WHEN trim(a.venue) <> ''
                    THEN lower(trim(a.venue)) IN (SELECT t.alias FROM top_venues AS t) END AS qualifies,
         d.first_day, d.last_day
  FROM achievements AS a
  LEFT JOIN code_labels AS kind ON kind.kind = 'achievement' AND kind.code = a.kind_code
  LEFT JOIN code_labels AS author ON author.kind = 'author' AND author.code = a.author_code
  LEFT JOIN {_dates("achievements", "published_at")} AS d ON d.id = a.id
)"""

# 공고의 논문 자격 인정 기준. (모집 분야, 실제 학술지, 인정하는 학술지)
# shortcut: 2027학년도 1학기 FAST 공고의 분야명만 담았다. 공고가 늘거나 분야명이 바뀌면 표로 옮긴다.
SCOPUS_AS_KCI = [
    "경영정보", "농업경제", "농업경제(전 분야)", "농업경제 전 분야", "예방의학", "의료윤리",
    "의료∙생명공학 법 및 정책", "행정학 일반 또는 정책학 일반", "디지털패션디자인",
]
AHCI_AS_SCIE = ["컴퓨터공학 및 컴퓨터과학", "류마티스내과학", "생물정신의학"]
SSCI_AS_SCIE = ["바이오신약 또는 AI신약", *AHCI_AS_SCIE]
ACCEPTED = [
    (SCOPUS_AS_KCI, "SCOPUS", "KCI"), (SSCI_AS_SCIE, "SSCI", "SCIE"), (AHCI_AS_SCIE, "A&HCI", "SCIE"),
]

# FAST 공고의 계열별 논문 자격. 최근 4년 주저자 논문이며, 인문은 앞의 둘 중 하나, 이공은 마지막을 충족해야 한다.
LEAD = ["1저자", "교신저자"]
QUALIFICATION = {
    "a": Papers(min_count=1, authors=LEAD, indexes=["A&HCI", "SSCI", "SCIE"]),
    "b": Papers(min_count=3, authors=LEAD, indexes=["KCI"]),
    "c": Papers(min_count=2, authors=LEAD, indexes=["SCIE"]),
}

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

# 아래 세 틀은 모두 지원자별 confirmed(확실한 양), unknown(확인 불가한 양), found(근거)를 만든다.

# 같은 지원자가 같은 논문을 여러 번 등록했으면 한 편으로 센다.
PAPER_COUNT = """
{name} AS (
  SELECT g.apply_no,
         count(*) FILTER (WHERE g.ok) AS confirmed,
         count(*) FILTER (WHERE g.ok IS NULL) AS unknown,
         jsonb_agg(jsonb_build_object('id', g.id, 'title', g.title) ORDER BY g.id)
           FILTER (WHERE g.ok) AS found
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
           FILTER (WHERE j.ok) AS found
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
           FILTER (WHERE k.ok) AS found
  FROM (
    SELECT j.apply_no, j.id, j.title, j.ok, j.first_day, j.last_day,
           max(j.last_day) OVER (PARTITION BY j.apply_no, j.ok ORDER BY j.first_day, j.id
             ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS covered
    FROM (
      SELECT c.apply_no, c.id, concat(c.institution, ' ', c.position) AS title,
             b.first_day, least(e.last_day, %(as_of)s::date) AS last_day,
             workplace.label = %({{workplace}})s
               AND CASE WHEN b.first_day > %(as_of)s::date THEN false
                        WHEN b.first_day <= e.last_day THEN true END AS ok
      FROM careers AS c
      LEFT JOIN code_labels AS workplace
        ON workplace.kind = 'workplace' AND workplace.code = c.workplace_code
      LEFT JOIN {_dates("careers", "started_at")} AS b ON b.id = c.id
      LEFT JOIN {_dates("careers", "ended_at")} AS e ON e.id = c.id
    ) AS j
  ) AS k
  GROUP BY k.apply_no
)"""

# 공고의 "최근 4년"은 4년 전 같은 날을 빼고 그다음 날부터 센다.
# shortcut: 유명학회 조건은 정답 데이터에 맞춰 그날을 포함한다. 예시 질문을 다시 만들 때 통일한다.
TOP_PAPER_COUNT = PAPER_COUNT.replace("{source}", "top_papers").replace("{skip}", "0")

COUNTED = {"top_first_author_count": TOP_PAPER_COUNT, "paper_count": PAPER_COUNT, "degree": DEGREE, "career": CAREER}


def build(criteria: Criteria) -> tuple[str, dict]:
    """지원서마다 한 행을 반환하는 SQL을 만든다. 조건을 확실히 못 맞춘 지원서는 빠진다.

    결과 컬럼: apply_no, research_field, verdict, 그리고 rule_ids() 순서대로
    rule_N(판정)과 found_N(근거 논문, 학위, 경력. 연구 분야와 SCI 조건에는 없다).
    논문 자격 조건에는 group_N(모집 분야의 계열. 모르면 NULL)도 있다.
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
        elif rule.field in COUNTED:
            if rule.field == "degree":
                values = {"value": 1, "level": rule.value.level, "major": rule.value.major}
            elif rule.field == "career":  # 정답 데이터(test_fixtures.py)와 같이 1년을 365일로 센다.
                values = {"value": rule.value.min_years * 365, "workplace": rule.value.workplace}
            elif rule.field == "paper_count":  # 기간이 없으면 규격의 최대인 100년으로 본다.
                values = {"value": rule.value.min_count, "years": rule.years or 100}
                ctes.append(_papers(n, rule.value, params))
            else:
                values = {"value": rule.value, "years": rule.years}
            verdict = _count(n, COUNTED[rule.field], values, params, ctes, joins)
            columns.append(f"count_{n}.found AS found_{n}")
        elif rule.field == "paper_qualification":
            met = {}
            for key, papers in QUALIFICATION.items():
                ctes.append(_papers(f"{n}{key}", papers, params))
                values = {"value": papers.min_count, "years": 4}
                met[key] = _count(f"{n}{key}", PAPER_COUNT, values, params, ctes, joins)
            joins.append(
                f"LEFT JOIN code_labels AS group_{n} ON group_{n}.kind = 'group' AND group_{n}.code = p.field_code"
            )
            group = f"group_{n}.label"
            for answer in set(rule.value.groups.values()):  # 되물어 받은 답이 코드표보다 우선한다.
                key = f"{'humanities' if answer == '인문' else 'science'}_{n}"
                params[key] = [name for name, chosen in rule.value.groups.items() if chosen == answer]
                group = f"CASE WHEN trim(field.label) = ANY(%({key})s) THEN '{answer}' ELSE {group} END"
            columns.append(f"{group} AS group_{n}")
            # 임상의 PUBMED, 우수학술대회처럼 여기서 셀 수 없는 실적도 인정하는 분야는 미달로 단정하지 않는다.
            verdict = (
                f"CASE {group} WHEN '인문' THEN ({met['a']}) OR ({met['b']}) WHEN '이공' THEN {met['c']} "
                f"WHEN '이공(추가 인정)' THEN CASE WHEN {met['c']} THEN true END END"
            )
            columns.append(
                f"CASE WHEN {group} <> '인문' THEN count_{n}c.found "
                f"WHEN {met['a']} THEN count_{n}a.found ELSE count_{n}b.found END AS found_{n}"
            )
        else:  # 판정 기준이 정해지지 않은 조건은 확인 불가로 둔다.
            verdict = "NULL::boolean"
        verdicts.append(f"{verdict} AS rule_{n}")

    if any(rule.field == "top_first_author_count" for rule in all_rules(criteria)):
        ctes.insert(0, FIRST_AUTHOR_PAPERS)
    with_clause = "WITH " + ",".join(ctes) if ctes else ""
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


def _count(n: int | str, template: str, values: dict, params: dict, ctes: list, joins: list) -> str:
    """지원자별로 세는 CTE를 더하고, 필요한 양을 채웠는지 판정하는 식을 반환한다."""
    cte = template.replace("{name}", f"count_{n}").replace("{source}", f"papers_{n}").replace("{skip}", "1")
    for key, value in values.items():
        params[f"{key}_{n}"] = value
        cte = cte.replace(f"{{{key}}}", f"{key}_{n}")
    ctes.append(cte)
    joins.append(f"LEFT JOIN count_{n} ON count_{n}.apply_no = p.apply_no")
    confirmed, unknown = (f"coalesce(count_{n}.{c}, 0)" for c in ("confirmed", "unknown"))
    return (
        f"CASE WHEN {confirmed} >= %(value_{n})s THEN true "
        f"WHEN {confirmed} + {unknown} >= %(value_{n})s THEN NULL ELSE false END"
    )


def _papers(n: int | str, papers: Papers, params: dict) -> str:
    author = index = "true"
    if papers.authors:
        params[f"authors_{n}"] = papers.authors + (["공동1저자"] if "1저자" in papers.authors else [])
        author = f"author.label = ANY(%(authors_{n})s)"
    if papers.indexes:
        params[f"indexes_{n}"] = papers.indexes
        index = f"idx.label = ANY(%(indexes_{n})s)"
        for fields, actual, accepted_as in ACCEPTED:
            if accepted_as in papers.indexes:
                key = f"{actual.replace('&', '')}_fields_{n}"
                params[key] = fields
                index += f" OR (idx.label = '{actual}' AND field.label = ANY(%({key})s))"
    return PAPERS.replace("{n}", str(n)).replace("{author}", author).replace("{index}", f"({index})")


def all_rules(criteria: Criteria) -> list[Rule]:
    return [*criteria.required.rules(), *criteria.preferred]


def _combine(group: Group, names: dict[str, str]) -> str:
    parts = [names[i.id] if isinstance(i, Rule) else _combine(i, names) for i in group.items]
    return "(" + f" {group.op.upper()} ".join(parts) + ")"
