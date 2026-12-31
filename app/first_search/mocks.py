"""Fixed M1 examples only. No natural-language parsing or candidate evaluation."""

from app.first_search.contracts import Criteria, Group, Matches, Unknown
from app.first_search.fixtures import (
    ALTERNATIVES,
    CASES,
    EVIDENCE,
    EXAMPLES,
    FIELDS,
    PAPER,
    REFERENCES,
    field,
    group,
    paper_field,
    signature,
)


class UnsupportedExample(Exception):
    """No canned response for this combination of conditions."""


ROBOTICS_OR_SCI = Group(
    op="or",
    items=[
        dict(field("로봇"), id="k1"),
        dict(field="sci_paper_count", operator="gte", value=1, id="k2"),
    ],
)


# Keep existing demo prompts working with the same application IDs as C.
PROMPTS = {
    **EXAMPLES,
    "로봇 분야 또는 SCI 논문이 있는 지원자": ROBOTICS_OR_SCI,
    **{
        q.removesuffix("지원자") + "교수": g
        for q, g in EXAMPLES.items()
        if q.endswith("지원자")
    },
    "인공지능 분야 교수를 찾아줘.": group([field("인공지능")]),
    "인공지능 분야 지원자를 찾아줘.": group([field("인공지능")]),
    "SCI 논문 3편 이상 교수": group(
        [dict(field="sci_paper_count", operator="gte", value=3)]
    ),
    "인공지능 또는 로봇 분야에서 최근 2년 내 유명학회에 1저자로 논문을 낸 교수": ALTERNATIVES,
}


class MockAI:
    def extract(self, content, as_of):
        required = PROMPTS.get(content.strip())
        if required is None:
            return None
        return {"as_of": as_of, "required": required.model_dump(exclude_none=True)}


def lookup(required: Group, as_of: str):
    values = signature(required)
    if values == signature(ALTERNATIVES) and as_of == PAPER["reference_date"]:
        return PAPER
    for case in CASES:
        if as_of == case["reference_date"] and values == signature(
            EXAMPLES[case["question"]]
        ):
            return case
    raise UnsupportedExample


def evidence_by_application(case, ids):
    rows = {ref: [] for ref in case["apply_nos"]}
    for category, refs in case["evidence"].items():
        field_name, kind = EVIDENCE[category]
        if category == "achievements":
            field_name = paper_field(case["criteria"]["paper"])
        for ref in refs:
            owner, title = REFERENCES[ref]
            rows[owner].append(
                dict(id=ref, type=kind, title=title, criterion_id=ids[field_name])
            )
    return rows


def profile_rows(rule):
    if rule.value not in FIELDS:
        raise UnsupportedExample
    return {
        ref: [
            dict(
                id=f"profile-{ref}",
                type="profile",
                title="연구 분야",
                criterion_id=rule.id,
            )
        ]
        for ref in FIELDS[rule.value]
    }


class MockSearch:
    def unavailable(self, criteria: Criteria):
        return [
            Unknown(criterion_id=r.id, reason="모의 응답 미제공")
            for r in (*criteria.required.rules(), *criteria.preferred)
            if r.field == "sci_paper_count"
        ]

    def search(self, criteria: Criteria):
        required = criteria.required
        rules = list(required.rules())
        ids = {rule.field: rule.id for rule in rules}
        date = criteria.as_of.isoformat()
        preferred_ids = {rule.id for rule in criteria.preferred}
        missing = [
            u for u in self.unavailable(criteria) if u.criterion_id in preferred_ids
        ]
        if signature(required) == signature(ROBOTICS_OR_SCI):
            rows = profile_rows(rules[0])
            missing.extend(
                Unknown(
                    criterion_id=rules[1].id,
                    application_id=ref,
                    reason="SCI 계열 인정 기준이 정해지지 않음",
                )
                for ref in sorted(
                    ref for refs in FIELDS.values() for ref in refs if ref not in rows
                )
            )
        elif (
            required.op == "and"
            and len(required.items) == 1
            and not isinstance(required.items[0], Group)
            and rules[0].field == "research_field"
        ):
            rows = profile_rows(rules[0])
        else:
            case = lookup(required, date)
            rows = evidence_by_application(case, ids)
            # Combined fixtures have both paper and degree unresolved for each unknown ID.
            missing.extend(
                Unknown(
                    criterion_id=rule.id, application_id=ref, reason="모의 확인 불가"
                )
                for ref in case["unknown_apply_nos"]
                for rule in rules
                if rule.field not in ("research_field", "field_group")
            )

        preferred = {}
        for rule in criteria.preferred:
            if rule.field == "sci_paper_count":
                continue
            if rule.field == "research_field" and rule.value in FIELDS:
                preferred[rule.id] = FIELDS[rule.value]
            else:
                preferred[rule.id] = lookup(Group(op="and", items=[rule]), date)[
                    "apply_nos"
                ]
        return Matches(
            items=[
                dict(
                    application_id=ref,
                    evidence=refs,
                    matched_preferred=[
                        key for key, hits in preferred.items() if ref in hits
                    ],
                )
                for ref, refs in rows.items()
            ],
            unverifiable=missing,
        )

    def search_within(
        self, criteria: Criteria, application_ids: frozenset[str]
    ) -> Matches:
        """Fixtures are complete in-memory sets with no database row limit."""
        result = self.search(criteria)
        return Matches(
            items=[
                row for row in result.items if row.application_id in application_ids
            ],
            unverifiable=[
                issue
                for issue in result.unverifiable
                if issue.application_id is None
                or issue.application_id in application_ids
            ],
        )
