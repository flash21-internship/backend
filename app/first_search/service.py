"""M1 state transitions. Only in-process mock services run inside the transaction."""

from uuid import uuid4

from psycopg.types.json import Jsonb
from pydantic import ValidationError

from app.conversations import repository as db
from app.first_search.contracts import (
    Confirmed,
    Criteria,
    Draft,
    Extractor,
    SearchService,
)


class StaleVersion(Exception):
    pass


class InvalidAI(Exception):
    pass


class AITimeout(Exception):
    pass


class SearchTimeout(Exception):
    pass


class InvalidEdit(Exception):
    pass


class Unverifiable(Exception):
    pass


def save_draft(conn, cid, draft):
    conn.execute(
        "UPDATE app.conversations SET draft=%s WHERE id=%s",
        (Jsonb(draft) if draft else None, cid),
    )


class FirstSearch:
    def __init__(self, ai: Extractor, search: SearchService):
        self.ai = ai
        self.search = search

    def extract(self, conn, cid, key, message):
        try:
            raw = self.ai.extract(message["content"], message["as_of"])
            if raw is None:
                return
            criteria = Criteria.model_validate(raw)
            if criteria.as_of != message["as_of"]:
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
        save_draft(conn, cid, draft)
        row = conn.execute(
            """
            INSERT INTO app.messages(conversation_id,role,content,request_key,as_of,draft)
            VALUES (%s,'assistant','검색 조건을 확인해 주세요.',%s,%s,%s) RETURNING id
        """,
            (cid, key, criteria.as_of, Jsonb(draft)),
        ).fetchone()
        message.update(assistant_message_id=row["id"], draft=draft, intent="search")

    def execute(self, owner, cid, key, operation, body):
        if operation not in {"search", "edit", "cancel", "confirm"}:
            raise ValueError("Unknown criteria operation")
        payload = body.model_dump(mode="json", exclude_none=True)
        with db.transaction() as conn:
            db.reserve(conn, f"{operation}:{owner}:{cid}", key)
            state = db.owned(conn, owner, cid, writing=True)
            saved = conn.execute(
                """
                SELECT payload,response FROM app.criteria_requests
                WHERE conversation_id=%s AND operation=%s AND request_key=%s
            """,
                (cid, operation, key),
            ).fetchone()
            if saved:
                if saved["payload"] != payload:
                    raise db.KeyConflict
                return saved["response"]
            if operation == "search":
                result = self.initial(conn, cid, state, body)
            else:
                result = self.change(conn, cid, state, operation, body)
            conn.execute(
                """
                INSERT INTO app.criteria_requests(conversation_id,operation,request_key,payload,response)
                VALUES (%s,%s,%s,%s,%s)
            """,
                (cid, operation, key, Jsonb(payload), Jsonb(result)),
            )
            return result

    def change(self, conn, cid, state, operation, body):
        current = conn.execute(
            "SELECT draft FROM app.conversations WHERE id=%s", (cid,)
        ).fetchone()["draft"]
        if (
            not current
            or current["draft_id"] != str(body.draft_id)
            or current["revision"] != body.revision
        ):
            raise StaleVersion
        if operation == "cancel":
            save_draft(conn, cid, None)
            return None
        data = {k: current[k] for k in Criteria.model_fields}
        data.update(
            body.model_dump(exclude={"draft_id", "revision"}, exclude_unset=True)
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
            save_draft(conn, cid, draft)
            return draft
        required = {rule.id for rule in criteria.required.rules()}
        if any(item.criterion_id in required for item in missing):
            raise Unverifiable
        version = (state["criteria_version"] or 0) + 1
        confirmed = Confirmed(
            **criteria.model_dump(), criteria_version=version, unverifiable=missing
        )
        conn.execute(
            "INSERT INTO app.criteria_versions(conversation_id,version,criteria) VALUES (%s,%s,%s)",
            (cid, version, Jsonb(confirmed.model_dump(mode="json"))),
        )
        conn.execute(
            "UPDATE app.conversations SET draft=NULL,criteria_version=%s WHERE id=%s",
            (version, cid),
        )
        return dict(
            criteria_version=version,
            candidate_version=state["candidate_version"],
            search_required=True,
        )

    def initial(self, conn, cid, state, body):
        if body.criteria_version != state["criteria_version"]:
            raise StaleVersion
        row = conn.execute(
            "SELECT * FROM app.initial_results WHERE conversation_id=%s AND criteria_version=%s",
            (cid, body.criteria_version),
        ).fetchone()
        if not row:
            saved = conn.execute(
                "SELECT criteria FROM app.criteria_versions WHERE conversation_id=%s AND version=%s",
                (cid, body.criteria_version),
            ).fetchone()["criteria"]
            criteria = Criteria.model_validate(
                {k: saved[k] for k in Criteria.model_fields}
            )
            try:
                matches = self.search.search(criteria)
            except TimeoutError:
                raise SearchTimeout from None
            version = (state["candidate_version"] or 0) + 1
            row = conn.execute(
                """
                INSERT INTO app.initial_results(conversation_id,criteria_version,candidate_version,matches)
                VALUES (%s,%s,%s,%s) RETURNING *
            """,
                (
                    cid,
                    body.criteria_version,
                    version,
                    Jsonb(matches.model_dump(mode="json")),
                ),
            ).fetchone()
            conn.execute(
                "UPDATE app.conversations SET active_result_id=%s,candidate_version=%s WHERE id=%s",
                (row["id"], version, cid),
            )
        return page(row, None, body.limit)


def read(owner, cid):
    with db.transaction() as conn:
        row = conn.execute(
            """
            SELECT c.draft,v.criteria AS confirmed FROM app.conversations c
            LEFT JOIN app.criteria_versions v ON v.conversation_id=c.id AND v.version=c.criteria_version
            WHERE c.id=%s AND c.user_id=%s
        """,
            (cid, owner),
        ).fetchone()
        if not row:
            raise db.NotFound
        return row


def result(owner, cid, rid, cursor, limit):
    with db.transaction() as conn:
        row = conn.execute(
            """
            SELECT r.* FROM app.initial_results r JOIN app.conversations c ON r.conversation_id=c.id
            WHERE r.id=%s AND c.id=%s AND c.user_id=%s
        """,
            (rid, cid, owner),
        ).fetchone()
        if not row:
            raise db.NotFound
        return page(row, cursor, limit)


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
        label=f"R{version}",
        source="mock",
        criteria_version=row["criteria_version"],
        candidate_version=version,
        base_result_id=None,
        total=len(items),
        items=items[start:end],
        next_cursor=f"{rid}:{end}" if end < len(items) else None,
        unverifiable=row["matches"]["unverifiable"],
    )
