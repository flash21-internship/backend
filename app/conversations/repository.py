"""Owner-scoped conversation persistence. All writes are transactional."""

from contextlib import contextmanager
from datetime import date
from uuid import UUID

import psycopg
from psycopg.rows import dict_row


class NotFound(Exception):
    pass


class InvalidCursor(Exception):
    pass


class KeyConflict(Exception):
    pass


class InProgress(Exception):
    pass


class StorageUnavailable(Exception):
    pass


@contextmanager
def transaction():
    try:
        with psycopg.connect(
            connect_timeout=3,
            options="-c statement_timeout=5000 -c timezone=UTC",
            row_factory=dict_row,
        ) as conn:
            yield conn
    except psycopg.Error:
        raise StorageUnavailable from None


def reserve(conn, scope, key):
    # Matching retries get a 409 while the original request is uncommitted.
    row = conn.execute(
        "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0)) AS acquired",
        (f"b03:{scope}:{key}",),
    ).fetchone()
    if not row["acquired"]:
        raise InProgress


def owned(conn, user_id, cid, *, writing=False):
    # Serialize appends to one conversation so sequence order matches commit order.
    sql = """SELECT id AS conversation_id, title, created_at, criteria_version, candidate_version, active_result_id FROM app.conversations
             WHERE user_id=%s AND id=%s"""
    if writing:
        sql += " FOR UPDATE"
    row = conn.execute(sql, (user_id, cid)).fetchone()
    if row is None:
        raise NotFound
    return row


def create(user_id: str, title: str, key: str):
    with transaction() as conn:
        reserve(conn, f"user:{user_id}", key)
        existing = conn.execute(
            """
            SELECT id AS conversation_id, title, created_at FROM app.conversations
            WHERE user_id=%s AND request_key=%s
        """,
            (user_id, key),
        ).fetchone()
        if existing:
            if existing["title"] != title:
                raise KeyConflict
            return existing
        return conn.execute(
            """
            INSERT INTO app.conversations(user_id,title,request_key) VALUES (%s,%s,%s)
            RETURNING id AS conversation_id, title, created_at
        """,
            (user_id, title, key),
        ).fetchone()


def detail(user_id: str, cid: UUID):
    with transaction() as conn:
        return owned(conn, user_id, cid)


def _page(rows, limit, id_field):
    return {
        "items": rows[:limit],
        "next_cursor": rows[limit - 1][id_field] if len(rows) > limit else None,
    }


def list_conversations(user_id: str, cursor: UUID | None, limit: int):
    with transaction() as conn:
        before = None
        if cursor:
            anchor = conn.execute(
                "SELECT position FROM app.conversations WHERE user_id=%s AND id=%s",
                (user_id, cursor),
            ).fetchone()
            if not anchor:
                raise InvalidCursor
            before = anchor["position"]
        rows = conn.execute(
            """
            SELECT id AS conversation_id, title, created_at, criteria_version, candidate_version, active_result_id FROM app.conversations
            WHERE user_id=%s AND (%s::bigint IS NULL OR position < %s)
            ORDER BY position DESC LIMIT %s
        """,
            (user_id, before, before, limit + 1),
        ).fetchall()
        return _page(rows, limit, "conversation_id")


def append_message(
    user_id: str,
    cid: UUID,
    content: str,
    as_of: date | None,
    key: str,
    *,
    on_saved=None,
):
    with transaction() as conn:
        reserve(conn, f"messages:{user_id}:{cid}", key)
        owned(conn, user_id, cid, writing=True)
        existing = conn.execute(
            """
            SELECT id AS user_message_id, content, requested_as_of, as_of, created_at
            FROM app.messages WHERE conversation_id=%s AND role='user' AND request_key=%s
        """,
            (cid, key),
        ).fetchone()
        if existing:
            if (
                existing.pop("requested_as_of") != as_of
                or existing["content"] != content
            ):
                raise KeyConflict
            assistant = conn.execute(
                """
                SELECT id AS assistant_message_id,draft FROM app.messages
                WHERE conversation_id=%s AND role='assistant' AND request_key=%s
            """,
                (cid, key),
            ).fetchone()
            if assistant:
                existing.update(assistant, intent="search")
            return existing
        message = conn.execute(
            """
            INSERT INTO app.messages(conversation_id,role,content,request_key,requested_as_of,as_of)
            VALUES (%s,'user',%s,%s,%s,COALESCE(%s::date,(clock_timestamp() AT TIME ZONE 'Asia/Seoul')::date))
            RETURNING id AS user_message_id,content,as_of,created_at
        """,
            (cid, content, key, as_of, as_of),
        ).fetchone()

        if on_saved:
            on_saved(conn, cid, key, message)
        return message


def list_messages(user_id: str, cid: UUID, cursor: UUID | None, limit: int):
    with transaction() as conn:
        owned(conn, user_id, cid)
        after = 0
        if cursor:
            anchor = conn.execute(
                "SELECT position FROM app.messages WHERE conversation_id=%s AND id=%s",
                (cid, cursor),
            ).fetchone()
            if not anchor:
                raise InvalidCursor
            after = anchor["position"]
        rows = conn.execute(
            """
            SELECT id AS message_id,role,content,as_of,created_at,draft FROM app.messages
            WHERE conversation_id=%s AND position > %s ORDER BY position LIMIT %s
        """,
            (cid, after, limit + 1),
        ).fetchall()
        return _page(rows, limit, "message_id")
