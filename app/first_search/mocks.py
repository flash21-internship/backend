"""Fixed M1 examples only. No natural-language parsing or candidate evaluation."""

from app.first_search.contracts import Criteria, Group, Matches, Unknown


class UnsupportedExample(Exception):
    """No canned response for this combination of conditions."""


def field(value):
    return {"field": "research_field", "operator": "eq", "value": value}


def paper(years, count=1):
    return {
        "field": "top_first_author_count",
        "operator": "gte",
        "value": count,
        "years": years,
    }


AI_EXAMPLES = {
    "인공지능 분야 교수를 찾아줘.": [field("인공지능")],
    "인공지능 분야 지원자를 찾아줘.": [field("인공지능")],
    "최근 2년 내 유명학회에 1저자로 논문을 낸 교수": [paper(2)],
    "최근 2년 내 유명학회 1저자 논문이 2편 이상인 교수": [paper(2, 2)],
    "로봇 분야에서 최근 3년 내 유명학회에 1저자로 논문을 낸 교수": [
        field("로봇"),
        paper(3),
    ],
    "데이터베이스 분야에서 최근 2년 내 유명학회에 1저자로 논문을 낸 교수": [
        field("데이터베이스"),
        paper(2),
    ],
    "SCI 논문 3편 이상 교수": [
        {"field": "sci_paper_count", "operator": "gte", "value": 3}
    ],
    "인공지능 또는 로봇 분야에서 최근 2년 내 유명학회에 1저자로 논문을 낸 교수": [
        {
            "op": "or",
            "items": [dict(field("인공지능"), id="k1"), dict(field("로봇"), id="k2")],
        },
        dict(paper(2), id="k3"),
    ],
}


class MockAI:
    def extract(self, content, as_of):
        example = AI_EXAMPLES.get(content.strip())
        if not example:
            return None
        items = [
            r if "op" in r or "id" in r else dict(r, id=f"k{i}")
            for i, r in enumerate(example, 1)
        ]
        return {"as_of": as_of, "required": {"op": "and", "items": items}}


# Each value is a fixed set of application -> evidence references, plus unresolved IDs.
TWO_YEARS = ("top_first_author_count", 1, 2)
AI_FIELD = ("research_field", "인공지능", None)
ROBOTICS = ("research_field", "로봇", None)
EXAMPLES = {
    (AI_FIELD,): ({"a1": [], "a5": [], "a7": []}, []),
    (ROBOTICS,): ({"a2": [], "a4": []}, []),
    (TWO_YEARS,): (
        {"a1": ["1"], "a2": ["5"], "a3": ["2", "10"], "a6": ["5"]},
        ["a4", "a5"],
    ),
    (("top_first_author_count", 2, 2),): ({"a3": ["2", "10"]}, []),
    (ROBOTICS, ("top_first_author_count", 1, 3)): ({"a2": ["5"], "a4": ["3"]}, []),
    (("research_field", "데이터베이스", None), TWO_YEARS): ({}, []),
    (("or", AI_FIELD, ROBOTICS), TWO_YEARS): ({"a1": ["1"], "a2": ["5"]}, ["a4", "a5"]),
}


def example_key(item):
    if isinstance(item, Group):
        return (item.op, *(example_key(child) for child in item.items))
    return (item.field, item.value, item.years)


class MockSearch:
    def unavailable(self, criteria: Criteria):
        return [
            Unknown(criterion_id=r.id, reason="모의 응답 미제공")
            for r in (*criteria.required.rules(), *criteria.preferred)
            if r.field == "sci_paper_count"
        ]

    def search(self, criteria: Criteria):
        rules = list(criteria.required.rules())
        op, *parts = example_key(criteria.required)
        key = tuple(parts)
        if op != "and" or key not in EXAMPLES:
            raise UnsupportedExample
        hits, unknown = EXAMPLES[key]
        if (
            key == (("or", AI_FIELD, ROBOTICS), TWO_YEARS)
            and criteria.as_of.isoformat() == "2023-12-31"
        ):
            hits, unknown = {}, ["a5"]
        items = []
        for ref, papers in hits.items():
            evidence = [
                dict(
                    id=p,
                    type="paper",
                    title=f"가상 논문 {p}",
                    criterion_id=rules[-1].id,
                )
                for p in papers
            ]
            if not evidence:
                evidence = [
                    dict(
                        id=f"profile-{ref}",
                        type="profile",
                        title="연구 분야",
                        criterion_id=rules[0].id,
                    )
                ]
            items.append(
                dict(
                    application_id=ref,
                    evidence=evidence,
                    matched_preferred=[
                        r.id
                        for r in criteria.preferred
                        if ref == "a1" and r.field == "top_first_author_count"
                    ],
                )
            )
        missing = self.unavailable(criteria) + [
            Unknown(
                criterion_id=rules[-1].id, application_id=ref, reason="모의 확인 불가"
            )
            for ref in unknown
        ]
        return Matches(items=items, unverifiable=missing)
