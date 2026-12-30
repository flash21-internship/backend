"""B의 SearchService 규격을 실제 DB 조회로 구현한다."""

from app import search_limits, source_db
from app.first_search.contracts import Criteria, Evidence, Matches, Row, SearchRejected, Unknown
from app.search import builder, runner

TYPES = {"top_first_author_count": "paper", "degree": "degree", "career": "career"}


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
        rules = builder.all_rules(criteria)
        preferred = {rule.id for rule in criteria.preferred}
        missing = self.unavailable(criteria)
        undecidable = {issue.criterion_id: issue.reason for issue in missing}

        # 충족과 확인 불가는 한도를 따로 센다. 어느 쪽도 일부만 돌려주지 않는다.
        rows = runner.fetch(*builder.build(criteria), self.connect, groups=2)
        met_count = sum(bool(row["verdict"]) for row in rows)
        if max(met_count, len(rows) - met_count) > search_limits.max_rows():
            raise SearchRejected("결과가 너무 많습니다. 조건을 좁혀 주세요.")

        items = []
        for row in rows:
            apply_no = row["apply_no"]
            met = [(n, rule) for n, rule in enumerate(rules) if row[f"rule_{n}"]]
            missing += [
                Unknown(
                    criterion_id=rule.id,
                    application_id=apply_no,
                    reason=undecidable.get(rule.id, "판정에 필요한 값이 없거나 해석할 수 없음"),
                )
                for n, rule in enumerate(rules)
                if row[f"rule_{n}"] is None
                # 기준이 없는 우대 조건은 모든 지원서가 같으므로 조건 단위로 한 번만 알린다.
                and not (rule.id in undecidable and rule.id in preferred)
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


def _evidence(row, met, fallback_rule_id) -> list[Evidence]:
    evidence = []
    for n, rule in met:
        if rule.field == "research_field":
            evidence.append(_profile(row, rule.id))
        for found in row.get(f"found_{n}") or []:
            title = (found["title"] or "").strip() or "(제목 없음)"
            evidence.append(Evidence(id=found["id"], type=TYPES[rule.field], title=title, criterion_id=rule.id))
    # "논문 0편 이상"처럼 근거 없이 충족되는 조건도 규격상 근거가 하나는 필요하다.
    return evidence or [_profile(row, met[0][1].id if met else fallback_rule_id)]


def _profile(row, rule_id) -> Evidence:
    title = f"연구 분야: {row['research_field'] or '확인 불가'}"
    return Evidence(id=f"profile-{row['apply_no']}", type="profile", title=title, criterion_id=rule_id)
