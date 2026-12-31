"""Translate C's fixed examples to B's criteria without evaluating applicants."""

import json
from pathlib import Path

from app.first_search.contracts import Group

CASES = json.loads(
    (Path(__file__).resolve().parents[2] / "db/expected.json").read_text(
        encoding="utf-8"
    )
)

# Only the ownership and display labels missing from expected.json, from db/seed.sql.
FIELDS = {
    "인공지능": ["A01", "A03", "A05", "A06", "A07", "A10"],
    "로봇": ["A02", "A04", "A09"],
    "데이터베이스": ["A08"],
}
REFERENCES = {
    "J01": ("A01", "가상 학술지 논문 1"),
    "J02": ("A02", "가상 학술지 논문 2"),
    "J03": ("A03", "가상 학술지 논문 3"),
    "J04": ("A03", "가상 학술지 논문 4"),
    "J08": ("A04", "가상 국내논문 1"),
    "J09": ("A04", "가상 국내논문 2"),
    "J10": ("A04", "가상 국내논문 3"),
    "R01": ("A01", "가상 논문 1"),
    "R03": ("A02", "가상 논문 5"),
    "R04": ("A03", "가상 논문 2"),
    "R05": ("A03", "가상 논문 10"),
    "R07": ("A04", "가상 논문 3"),
    "R10": ("A06", "가상 논문 5"),
    "R14": ("A09", "가상 논문 2"),
    "E01": ("A01", "컴퓨터공학 박사"),
    "E03": ("A03", "컴퓨터공학 박사"),
    "E07": ("A09", "컴퓨터공학 박사"),
    "C01": ("A01", "가상전자 연구원"),
    "C08": ("A08", "예시데이터 연구원"),
    "C09": ("A08", "샘플데이터 팀장"),
    "C12": ("A01", "샘플대학교 연구교수"),
}
EVIDENCE = {
    "achievements": ("top_first_author_count", "paper"),
    "degrees": ("degree", "degree"),
    "careers": ("career", "career"),
}


def field(value):
    return {"field": "research_field", "operator": "eq", "value": value}


def paper_field(paper):
    if paper["first_author"]:
        if paper.get("journal_index") == "SCIE":
            return "scie_first_author_count"
        if paper.get("top_venue"):
            return "top_first_author_count"
    elif paper.get("journal_index") == "KCI":
        return "paper_count"
    raise ValueError("Unsupported mock paper criteria")


def conditions(spec):
    items = []
    if spec["field"]:
        items.append(field(spec["field"]))
    if spec.get("group"):
        items.append(
            dict(field="field_group", operator="eq", value={"group": spec["group"]})
        )
    if paper := spec["paper"]:
        name, count = paper_field(paper), paper["min_count"]
        if name == "paper_count":
            count = {"min_count": count, "indexes": [paper["journal_index"]]}
        items.append(
            dict(
                field=name,
                operator="gte",
                value=count,
                years=paper["years"],
            )
        )
    if spec["degree"]:
        items.append(dict(field="degree", operator="eq", value=spec["degree"]))
    if spec["career"]:
        items.append(dict(field="career", operator="gte", value=spec["career"]))
    return items


def group(items):
    return Group(
        op="and", items=[dict(item, id=f"k{i}") for i, item in enumerate(items, 1)]
    )


def signature(group):
    """Use the condition values even when a client edits the card's rule IDs."""
    return group.op, [
        signature(item) if isinstance(item, Group) else item.model_dump(exclude={"id"})
        for item in group.items
    ]


EXAMPLES = {case["question"]: group(conditions(case["criteria"])) for case in CASES}
PAPER = next(case for case in CASES if case["id"] == "paper-2y")
ALTERNATIVES = Group(
    op="and",
    items=[
        {
            "op": "or",
            "items": [dict(field("인공지능"), id="k1"), dict(field("로봇"), id="k2")],
        },
        dict(conditions(PAPER["criteria"])[0], id="k3"),
    ],
)
