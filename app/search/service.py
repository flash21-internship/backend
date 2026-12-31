"""B의 SearchService 규격을 실제 DB 조회로 구현한다."""

from app import source_db
from app.first_search.contracts import Criteria, Evidence, Matches, Row, Unknown
from app.search import builder, runner

TYPES = {
    **dict.fromkeys(builder.PAPER_FILTERS, "paper"),
    "paper_count": "paper",
    "degree": "degree",
    "career": "career",
}

REASONS = {
    "research_field": "모집 분야가 비어 있음",
    "field_group": "모집 분야가 비어 있음",
    "top_first_author_count": "논문의 학회, 저자 구분 또는 게재일을 확인할 수 없음",
    "scie_first_author_count": "논문의 학술지 분류, 저자 구분 또는 게재일을 확인할 수 없음",
    "paper_count": "논문의 학술지 등급, 저자 구분 또는 게재일을 확인할 수 없음",
    "degree": "학위 구분, 전공 또는 취득일을 확인할 수 없음",
    "career": "직장 구분 또는 근무 기간을 확인할 수 없음",
}


class DatabaseSearch:
    def __init__(self, connect: runner.Connect = source_db.connect):
        self.connect = connect

    def unavailable(self, criteria: Criteria) -> list[Unknown]:
        return [
            Unknown(criterion_id=rule.id, reason="SCI 계열 인정 기준이 정해지지 않음")
            for rule in builder.all_rules(criteria)
            if rule.field == "sci_paper_count"
        ]

    def search(self, criteria: Criteria) -> Matches:
        return self._run(criteria, None)

    def search_within(self, criteria: Criteria, application_ids: frozenset[str]) -> Matches:
        """앞 결과의 지원서 안에서만 찾는다. 범위 밖 지원서는 건수 제한과 확인 불가에도 들어가지 않는다."""
        return self._run(criteria, sorted(application_ids))  # None은 전체 검색이 되지 않고 오류가 난다.

    def _run(self, criteria: Criteria, application_ids: list[str] | None) -> Matches:
        rules = builder.all_rules(criteria)
        preferred = {rule.id for rule in criteria.preferred}
        unavailable = {issue.criterion_id: issue for issue in self.unavailable(criteria)}
        missing = [issue for key, issue in unavailable.items() if key in preferred]

        items = []
        for row in runner.candidates(*builder.build(criteria, application_ids), self.connect):
            apply_no = row["apply_no"]
            met = [(n, rule) for n, rule in enumerate(rules) if row[f"rule_{n}"]]
            missing += [
                Unknown(
                    criterion_id=rule.id,
                    application_id=apply_no,
                    **_reason(row, n, rule, unavailable),
                )
                for n, rule in enumerate(rules)
                if row[f"rule_{n}"] is None
                and not (rule.id in preferred and rule.id in unavailable)
                # 충족이 확정된 지원서는 결과에 영향이 없는 필수 조건을 다시 알리지 않는다.
                and (rule.id in preferred) == bool(row["verdict"])
            ]
            if row["verdict"]:
                items.append(
                    Row(
                        application_id=apply_no,
                        research_field=row["research_field"],
                        evidence=_evidence(row, met, rules[0].id),
                        matched_preferred=[rule.id for _, rule in met if rule.id in preferred],
                    )
                )
        return Matches(items=items, unverifiable=missing)


def _reason(row, n, rule, unavailable) -> dict:
    if rule.id in unavailable:
        return {"reason": unavailable[rule.id].reason}
    if rule.field == "field_group" and row["research_field"]:
        field = row["research_field"]
        return {"reason": f"모집 분야 '{field}'의 계열을 알 수 없음", "ask_group_of": field}
    missing = row.get(f"missing_{n}") or []
    return {
        "reason": REASONS.get(rule.field, "판정에 필요한 값이 없거나 해석할 수 없음"),
        "ask_ongoing": any(record.get("open") for record in missing) and not rule.value.ongoing,
        "records": [{"id": r["id"], "title": (r["title"] or "").strip() or "(제목 없음)"} for r in missing],
    }


def _evidence(row, met, fallback_rule_id) -> list[Evidence]:
    evidence = []
    for n, rule in met:
        if rule.field in ("research_field", "field_group"):
            evidence.append(_profile(row, rule.id))
        elif rule.decisions.get(row["apply_no"]) and not row.get(f"found_{n}"):
            evidence.append(_profile(row, rule.id, "사용자가 충족으로 확인함"))
        for found in row.get(f"found_{n}") or []:
            title = (found["title"] or "").strip() or "(제목 없음)"
            evidence.append(Evidence(id=found["id"], type=TYPES[rule.field], title=title, criterion_id=rule.id))
    # "논문 0편 이상"처럼 근거 없이 충족되는 조건도 규격상 근거가 하나는 필요하다.
    return evidence or [_profile(row, met[0][1].id if met else fallback_rule_id)]


def _profile(row, rule_id, title=None) -> Evidence:
    title = title or f"연구 분야: {row['research_field'] or '확인 불가'}"
    return Evidence(id=f"profile-{row['apply_no']}", type="profile", title=title, criterion_id=rule_id)
