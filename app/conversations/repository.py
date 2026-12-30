"""Owner-scoped conversation persistence. All writes are transactional."""

from datetime import date
from uuid import UUID

from psycopg.rows import dict_row

from app.db.connection import connect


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


def transaction():
    return connect(StorageUnavailable, row_factory=dict_row)


def reserve(conn, scope, key, *, session=False):
    # Matching retries get a 409 while the original request is uncommitted.
    # A session lock also survives commits, until this dedicated connection closes.
    lock = "pg_try_advisory_lock" if session else "pg_try_advisory_xact_lock"
    row = conn.execute(
        f"SELECT {lock}(hashtextextended(%s, 0)) AS acquired",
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
    extract=None,
    save_reply=None,
):
    with transaction() as conn:
        reserve(conn, f"messages:{user_id}:{cid}", key, session=True)
        owned(conn, user_id, cid)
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
                SELECT id AS assistant_message_id,content AS assistant_content,draft FROM app.messages
                WHERE conversation_id=%s AND role='assistant' AND request_key=%s
            """,
                (cid, key),
            ).fetchone()
            if assistant:
                existing.update(assistant, intent="search" if assistant["draft"] else None)
            return existing
        resolved = as_of or conn.execute(
            "SELECT (clock_timestamp() AT TIME ZONE 'Asia/Seoul')::date AS today"
        ).fetchone()["today"]
        # Only reads so far. Release the transaction while the model runs.
        conn.commit()
        reply = extract(content, resolved) if extract else None
        owned(conn, user_id, cid, writing=True)
        message = conn.execute(
            """
            INSERT INTO app.messages(conversation_id,role,content,request_key,requested_as_of,as_of)
            VALUES (%s,'user',%s,%s,%s,%s)
            RETURNING id AS user_message_id,content,as_of,created_at
        """,
            (cid, content, key, as_of, resolved),
        ).fetchone()

        if reply:
            save_reply(conn, cid, key, message, reply)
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
