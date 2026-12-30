"""Synthetic M1 fixtures, adapted from C's PR #6. No actual SQL or AI calls."""

import re
from calendar import monthrange
from datetime import date

from app.first_search.contracts import Criteria, Evidence, Group, Matches, Row, Unknown

# Only distinct qualifying first-author papers are listed. None marks missing
# publication date or authorship. A paper with no qualifying data is omitted.
PROFILES = {
    "1": ("김민준", "인공지능", {"1": "2025-12-05"}),
    "2": ("김민준", "로봇", {"5": "2025-12-05"}),
    "3": ("이서연", "컴퓨터비전", {"2": "2024-12-31", "10": "2026-06-10"}),
    "4": ("박도윤", "로봇", {"3": "2024-12-30", "8": None}),
    "5": ("최지우", "인공지능", {"4": None}),
    "6": ("정하은", "자연어처리", {"5": "2025-12-05"}),
    "7": ("강시우", "인공지능", {}),
    "8": ("윤서준", "데이터베이스", {"9": "2027-01-15"}),
}


class MockAI:
    def extract(self, content, as_of):
        fields = re.findall(
            r"인공지능|컴퓨터비전|자연어처리|데이터베이스|로봇", content
        )
        if "교수" not in content and "검색" not in content:
            return None
        items = []
        for field in dict.fromkeys(fields):
            items.append(dict(field="research_field", operator="eq", value=field))
        count = re.search(r"(\d{1,5})\s*편", content)
        years = re.search(r"최근\s*(\d{1,3})\s*년", content)
        if "유명학회" in content and "1저자" in content and years:
            items.append(
                dict(
                    field="top_first_author_count",
                    operator="gte",
                    value=int(count[1]) if count else 1,
                    years=int(years[1]),
                )
            )
        if "SCI" in content.upper():
            items.append(
                dict(
                    field="sci_paper_count",
                    operator="gte",
                    value=int(count[1]) if count else 1,
                )
            )
        if not items:
            return None
        for i, rule in enumerate(items, 1):
            rule["id"] = f"k{i}"
        field_count = len(set(fields))
        if "또는" in content and field_count > 1:
            alternatives = {"op": "or", "items": items[:field_count]}
            if len(items) == field_count:
                return {"as_of": as_of, "required": alternatives}
            items = [alternatives, *items[field_count:]]
        return {"as_of": as_of, "required": {"op": "and", "items": items}}


def evaluate(item, pid, as_of):
    """Return match, evidence and unresolved conditions using three-valued logic."""
    if isinstance(item, Group):
        parts = [evaluate(child, pid, as_of) for child in item.items]
        decisive = item.op == "or"
        if any(value is decisive for value, _, _ in parts):
            return decisive, [e for ok, ev, _ in parts if ok for e in ev], []
        unknown = [u for _, _, missing in parts for u in missing]
        return (
            (None if unknown else not decisive),
            [e for _, ev, _ in parts for e in ev],
            unknown,
        )
    _, field, papers = PROFILES[pid]
    profile = Evidence(
        id=f"profile-{pid}", type="profile", title="연구 분야", criterion_id=item.id
    )
    if item.field == "research_field":
        return (True, [profile], []) if field == item.value else (False, [], [])
    if item.field == "sci_paper_count":
        return None, [], [Unknown(criterion_id=item.id, reason="SCI 자료 미제공")]
    year = max(1, as_of.year - item.years)
    start = date(year, as_of.month, min(as_of.day, monthrange(year, as_of.month)[1]))
    hits = [
        Evidence(id=k, type="paper", title=f"가상 논문 {k}", criterion_id=item.id)
        for k, v in papers.items()
        if v and start <= date.fromisoformat(v) <= as_of
    ]
    if len(hits) >= item.value:
        return True, hits or [profile.model_copy(update={"title": "최소 편수 0편"})], []
    # Paper 8 has a publication date but no author order. Paper 4 has no date.
    uncertain = ("4" in papers) or (
        "8" in papers and start <= date(2026, 6, 1) <= as_of
    )
    if uncertain and len(hits) + 1 >= item.value:
        return (
            None,
            [],
            [
                Unknown(
                    criterion_id=item.id,
                    professor_id=pid,
                    reason="게재일 또는 저자 순서 미확인",
                )
            ],
        )
    return False, [], []


class MockSearch:
    def unavailable(self, criteria: Criteria):
        return [
            Unknown(criterion_id=r.id, reason="SCI 자료 미제공")
            for r in (*criteria.required.rules(), *criteria.preferred)
            if r.field == "sci_paper_count"
        ]

    def search(self, criteria: Criteria):
        rows = []
        missing = self.unavailable(criteria)
        for pid, (name, field, _) in PROFILES.items():
            matched, evidence, unknown = evaluate(
                criteria.required, pid, criteria.as_of
            )
            missing.extend(unknown)
            if not matched:
                continue
            preferred = []
            for rule in criteria.preferred:
                ok, extra, unresolved = evaluate(rule, pid, criteria.as_of)
                if ok:
                    preferred.append(rule.id)
                    evidence.extend(extra)
                missing.extend(u for u in unresolved if u.professor_id)
            rows.append(
                Row(
                    professor_id=pid,
                    name=name,
                    research_field=field,
                    evidence=evidence,
                    matched_preferred=preferred,
                )
            )
        return Matches(items=rows, unverifiable=missing)
