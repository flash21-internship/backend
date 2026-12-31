"""Criteria and result history state transitions."""

from uuid import uuid4

from pydantic import ValidationError

from app.conversations import repository as db
from app.first_search import repository as store
from app.first_search.contracts import (
    Confirmed,
    Criteria,
    Draft,
    Extractor,
    Matches,
    SearchService,
    SearchUnavailable,
)
from app.first_search.mocks import MockSearch
from app.first_search.schemas import State


class StaleVersion(Exception):
    pass


class InvalidAI(Exception):
    pass


class InvalidSearchResponse(Exception):
    pass


class AITimeout(Exception):
    pass


class SearchTimeout(Exception):
    pass


class InvalidEdit(Exception):
    pass


class Unverifiable(Exception):
    pass


class FirstSearch:
    def __init__(self, ai: Extractor, search: SearchService):
        self.ai = ai
        self.search = search
        self.source = "mock" if isinstance(search, MockSearch) else "database"

    def extract(self, content, as_of):
        """Call the model and return the assistant's text and draft, or None. No DB access."""
        try:
            raw = self.ai.extract(content, as_of)
            if raw is None:
                return None
            notice = raw.pop("notice", None)
            if notice is not None and not isinstance(notice, str):
                raise InvalidAI
            if raw.get("required") is None and notice:
                return notice, None
            criteria = Criteria.model_validate(raw)
            if criteria.as_of != as_of:
                raise InvalidAI
        except TimeoutError:
            raise AITimeout from None
        except ValueError:
            raise InvalidAI from None
        draft = Draft(
            **criteria.model_dump(),
            draft_id=uuid4(),
            revision=1,
            unverifiable=self.search.unavailable(criteria),
        ).model_dump(mode="json")
        text = "검색 조건을 확인해 주세요."
        return f"{text} {notice}" if notice else text, draft

    @staticmethod
    def save_reply(conn, cid, key, message, reply):
        content, draft = reply
        if draft:
            store.save_draft(conn, cid, draft)
        message_id = store.insert_assistant(
            conn, cid, key, message["as_of"], content, draft
        )
        message.update(
            assistant_message_id=message_id,
            assistant_content=content,
            draft=draft,
            intent="search" if draft else None,
        )

    def execute(self, owner, cid, key, operation, body):
        if operation not in {"search", "edit", "cancel", "confirm", "select"}:
            raise ValueError("Unknown criteria operation")
        payload = body.model_dump(mode="json", exclude_none=True)
        with db.transaction() as conn:
            db.reserve(conn, f"{operation}:{owner}:{cid}", key)
            state = db.owned(conn, owner, cid, writing=True)
            saved = store.previous_request(conn, cid, operation, key)
            if saved:
                if operation == "confirm":
                    saved["payload"].setdefault("scope", {"type": "initial"})
                    saved["response"].setdefault("scope", {"type": "initial"})
                if saved["payload"] != payload:
                    raise db.KeyConflict
                response = saved["response"]
                if operation == "search" and "criteria" not in response:
                    version = store.confirmed(conn, cid, response["criteria_version"])
                    response.update(scope=version["scope"], criteria=card(version))
                return response
            if operation == "search":
                result = self.run_search(conn, owner, cid, state, body)
            elif operation == "select":
                selected = store.selection(conn, cid)
                if selected["selection_revision"] != body.selection_revision:
                    raise StaleVersion
                target = resolve_target(conn, cid, selected, body.target)
                result = State.model_validate(
                    store.select_result(conn, cid, target["id"])
                ).model_dump(mode="json")
            else:
                result = self.change(conn, cid, state, operation, body)
            store.record_request(conn, cid, operation, key, payload, result)
            return result

    def change(self, conn, cid, state, operation, body):
        current = store.draft(conn, cid)
        if (
            not current
            or current["draft_id"] != str(body.draft_id)
            or current["revision"] != body.revision
        ):
            raise StaleVersion
        if operation == "cancel":
            store.save_draft(conn, cid, None)
            return None
        data = {k: current[k] for k in Criteria.model_fields}
        data.update(
            body.model_dump(
                exclude={"draft_id", "revision", "scope"}, exclude_unset=True
            )
        )
        try:
            criteria = Criteria.model_validate(data)
        except ValidationError:
            raise InvalidEdit from None
        missing = self.search.unavailable(criteria)
        if operation == "edit":
            draft = Draft(
                **criteria.model_dump(),
                draft_id=body.draft_id,
                revision=body.revision + 1,
                unverifiable=missing,
            ).model_dump(mode="json")
            store.save_draft(conn, cid, draft)
            return draft
        if not criteria.required.can_match({item.criterion_id for item in missing}):
            raise Unverifiable
        version = (state["criteria_version"] or 0) + 1
        confirmed = Confirmed(
            **criteria.model_dump(), criteria_version=version, unverifiable=missing
        )
        scope = body.scope.model_dump(mode="json")
        if body.scope.type != "initial":
            resolve_target(
                conn, cid, store.selection(conn, cid), body.scope, self.source
            )
        store.confirm(conn, cid, version, confirmed, scope)
        return dict(
            criteria_version=version,
            candidate_version=state["candidate_version"],
            search_required=True,
            scope=scope,
        )

    def run_search(self, conn, owner, cid, state, body):
        if body.criteria_version != state["criteria_version"]:
            raise StaleVersion
        saved = store.confirmed(conn, cid, body.criteria_version)
        if saved["scope"] != body.scope.model_dump(mode="json"):
            raise StaleVersion
        row = store.existing_result(conn, cid, body.criteria_version)
        if row:
            return page(row, None, body.limit)

        store.reserve_search(conn, cid)
        selected = store.selection(conn, cid)
        criteria = Criteria.model_validate(card(saved))
        parent = allowed = None
        version = (selected["candidate_version"] or 0) + 1
        if body.scope.type != "initial":
            target = resolve_target(conn, cid, selected, body.scope, self.source)
            parent = target["id"]
            version = target["candidate_version"]
            root = (
                target
                if parent == selected["root_result_id"]
                else store.pool(conn, cid, selected["root_result_id"])
            )
            if (
                root["source"] != self.source
                or None in root["ids"]
                or None in target["ids"]
            ):
                raise StaleVersion
            allowed = frozenset(root["ids"]).intersection(target["ids"])

        # Release the row for edits while the session-level search lock stays held.
        conn.commit()
        matches = self.fetch_matches(criteria, allowed)
        current = db.owned(conn, owner, cid, writing=True)
        if (
            body.criteria_version != current["criteria_version"]
            or store.selection(conn, cid) != selected
        ):
            raise StaleVersion
        row = store.activate(
            conn, cid, body.criteria_version, version, matches, self.source, parent
        )
        return page(row, None, body.limit)

    def fetch_matches(
        self, criteria: Criteria, allowed: frozenset[str] | None = None
    ) -> Matches:
        try:
            if allowed is None:
                raw = self.search.search(criteria)
            elif not allowed:
                return Matches(items=[], unverifiable=[])
            else:
                # C-06 is optional. Never emulate it with an unscoped, capped DB query.
                within = getattr(self.search, "search_within", None)
                if not callable(within):
                    raise SearchUnavailable
                raw = within(criteria, allowed)
            if isinstance(raw, Matches):
                raw = raw.model_dump()
            matches = Matches.model_validate(raw)
            validate_references(matches, criteria)
            if allowed is not None and (
                any(row.application_id not in allowed for row in matches.items)
                or any(
                    u.application_id is not None and u.application_id not in allowed
                    for u in matches.unverifiable
                )
            ):
                raise InvalidSearchResponse
            return matches
        except ValidationError:
            raise InvalidSearchResponse from None
        except TimeoutError:
            raise SearchTimeout from None


def resolve_target(conn, cid, selected, scope, source=None):
    if scope.candidate_version != selected["candidate_version"]:
        raise StaleVersion
    rid = scope.result_id if scope.type == "result" else selected["root_result_id"]
    target = store.pool(conn, cid, rid)
    if target["candidate_version"] != scope.candidate_version or (
        source is not None and target["source"] != source
    ):
        raise StaleVersion
    return target


def card(row):
    return {k: row["criteria"][k] for k in Criteria.model_fields}


def result(owner, cid, rid, cursor, limit):
    return page(store.result(owner, cid, rid), cursor, limit)


def validate_references(matches, criteria):
    preferred = {rule.id for rule in criteria.preferred}
    known = preferred | {rule.id for rule in criteria.required.rules()}
    for item in matches.items:
        if not set(item.matched_preferred) <= preferred or any(
            e.criterion_id not in known for e in item.evidence
        ):
            raise InvalidSearchResponse
    if any(issue.criterion_id not in known for issue in matches.unverifiable):
        raise InvalidSearchResponse


def page(row, cursor, limit):
    rid = str(row["id"])
    items = row["matches"]["items"]
    start = 0
    if cursor is not None:
        prefix, _, offset = cursor.partition(":")
        if (
            prefix != rid
            or not offset.isascii()
            or not offset.isdecimal()
            or not 0 < int(offset) < len(items)
        ):
            raise db.InvalidCursor
        start = int(offset)
    end = start + limit
    version = row["candidate_version"]
    return dict(
        result_id=rid,
        label=f"R{row['result_no']}",
        criteria=card(row),
        scope=row["scope"],
        source=row["source"],
        criteria_version=row["criteria_version"],
        candidate_version=version,
        base_result_id=str(row["base_result_id"]) if row["base_result_id"] else None,
        total=len(items),
        items=items[start:end],
        next_cursor=f"{rid}:{end}" if end < len(items) else None,
        unverifiable=row["matches"]["unverifiable"],
    )
