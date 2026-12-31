"""Persistence for criteria and results. Writers use the caller's locked transaction."""

from psycopg.types.json import Jsonb

from app.conversations import repository as db


def save_draft(conn, cid, draft):
    conn.execute(
        "UPDATE app.conversations SET draft=%s WHERE id=%s",
        (Jsonb(draft) if draft else None, cid),
    )


def insert_assistant(conn, cid, key, as_of, content, draft):
    row = conn.execute(
        """
        INSERT INTO app.messages(conversation_id,role,content,request_key,as_of,draft)
        VALUES (%s,'assistant',%s,%s,%s,%s) RETURNING id
    """,
        (cid, content, key, as_of, Jsonb(draft) if draft else None),
    ).fetchone()
    return row["id"]


def previous_request(conn, cid, operation, key):
    saved = conn.execute(
        """
        SELECT payload,response FROM app.criteria_requests
        WHERE conversation_id=%s AND operation=%s AND request_key=%s
    """,
        (cid, operation, key),
    ).fetchone()
    return saved


def record_request(conn, cid, operation, key, payload, result):
    conn.execute(
        """
        INSERT INTO app.criteria_requests(conversation_id,operation,request_key,payload,response)
        VALUES (%s,%s,%s,%s,%s)
    """,
        (cid, operation, key, Jsonb(payload), Jsonb(result)),
    )


def draft(conn, cid):
    current = conn.execute(
        "SELECT draft FROM app.conversations WHERE id=%s", (cid,)
    ).fetchone()["draft"]
    return current


def confirm(conn, cid, version, confirmed, scope):
    conn.execute(
        "INSERT INTO app.criteria_versions(conversation_id,version,criteria,scope) VALUES (%s,%s,%s,%s)",
        (
            cid,
            version,
            Jsonb(confirmed.model_dump(mode="json")),
            Jsonb(scope),
        ),
    )
    conn.execute(
        "UPDATE app.conversations SET draft=NULL,criteria_version=%s WHERE id=%s",
        (version, cid),
    )


def reserve_search(conn, cid):
    # This dedicated connection closes on success or error. Its session lock
    # survives the read commit without blocking messages or criteria changes.
    acquired = conn.execute(
        "SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS acquired",
        (f"initial-search:{cid}",),
    ).fetchone()["acquired"]
    if not acquired:
        raise db.InProgress


RESULT_SQL = """
    SELECT r.*, v.scope, v.criteria
    FROM app.initial_results r JOIN app.criteria_versions v
      ON v.conversation_id=r.conversation_id AND v.version=r.criteria_version
"""


def existing_result(conn, cid, criteria_version):
    return conn.execute(
        RESULT_SQL + " WHERE r.conversation_id=%s AND r.criteria_version=%s",
        (cid, criteria_version),
    ).fetchone()


def confirmed(conn, cid, criteria_version):
    return conn.execute(
        "SELECT criteria, scope FROM app.criteria_versions WHERE conversation_id=%s AND version=%s",
        (cid, criteria_version),
    ).fetchone()


def activate(conn, cid, criteria_version, version, matches, source, parent=None):
    # The conversation row is locked by the caller until the response is recorded.
    row = conn.execute(
        """
        INSERT INTO app.initial_results
            (conversation_id,criteria_version,candidate_version,matches,source,base_result_id,result_no)
        SELECT %s,%s,%s,%s,%s,%s,coalesce(max(result_no),0)+1
        FROM app.initial_results WHERE conversation_id=%s RETURNING id
        """,
        (
            cid,
            criteria_version,
            version,
            Jsonb(matches.model_dump(mode="json")),
            source,
            parent,
            cid,
        ),
    ).fetchone()
    conn.execute(
        """UPDATE app.conversations SET active_result_id=%s,candidate_version=%s,
           selection_revision=selection_revision+1 WHERE id=%s""",
        (row["id"], version, cid),
    )
    return existing_result(conn, cid, criteria_version)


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


def result(owner, cid, rid):
    with db.transaction() as conn:
        row = conn.execute(
            RESULT_SQL
            + """ JOIN app.conversations c ON r.conversation_id=c.id
            WHERE r.id=%s AND c.id=%s AND c.user_id=%s
        """,
            (rid, cid, owner),
        ).fetchone()
        if not row:
            raise db.NotFound
        return row


def selection(conn, cid):
    return conn.execute(
        """SELECT c.candidate_version,c.active_result_id,c.selection_revision,
                  r.id AS root_result_id
           FROM app.conversations c LEFT JOIN app.initial_results r
             ON c.id=r.conversation_id AND c.candidate_version=r.candidate_version
             AND r.base_result_id IS NULL
           WHERE c.id=%s""",
        (cid,),
    ).fetchone()


def select_result(conn, cid, rid):
    conn.execute(
        """UPDATE app.conversations SET active_result_id=%s,
           selection_revision=selection_revision+1
           WHERE id=%s AND active_result_id IS DISTINCT FROM %s""",
        (rid, cid, rid),
    )
    return selection(conn, cid)


def pool(conn, cid, rid):
    row = conn.execute(
        """SELECT id, candidate_version, source,
             ARRAY(SELECT item->>'application_id'
                   FROM jsonb_array_elements(matches->'items') item) AS ids
           FROM app.initial_results WHERE conversation_id=%s AND id=%s""",
        (cid, rid),
    ).fetchone()
    if not row:
        raise db.NotFound
    return row


def history(owner, cid, cursor, limit):
    with db.transaction() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        db.owned(conn, owner, cid)
        before = None
        if cursor is not None:
            prefix, _, value = cursor.partition(":")
            if (
                prefix != str(cid)
                or not value.isascii()
                or not value.isdecimal()
                or not 0 < int(value) <= 2147483647
            ):
                raise db.InvalidCursor
            before = int(value)
            if not conn.execute(
                "SELECT 1 FROM app.initial_results WHERE conversation_id=%s AND result_no=%s",
                (cid, before),
            ).fetchone():
                raise db.InvalidCursor

        pending = conn.execute(
            """SELECT c.criteria_version, v.scope
               FROM app.conversations c JOIN app.criteria_versions v
                 ON c.id=v.conversation_id AND c.criteria_version=v.version
               WHERE c.id=%s AND NOT EXISTS (
                   SELECT 1 FROM app.initial_results r WHERE r.conversation_id=c.id
                   AND r.criteria_version=c.criteria_version)""",
            (cid,),
        ).fetchone()
        rows = conn.execute(
            """SELECT r.id AS result_id, r.result_no, r.source,
                      r.criteria_version, r.candidate_version, r.base_result_id, v.scope,
                      jsonb_array_length(r.matches->'items') AS total,
                      (SELECT count(DISTINCT coalesce(u->>'application_id',u->>'professor_id'))
                       FROM jsonb_array_elements(r.matches->'unverifiable') u) AS unverifiable_total
               FROM app.initial_results r JOIN app.criteria_versions v
                 ON r.conversation_id=v.conversation_id AND r.criteria_version=v.version
               WHERE r.conversation_id=%s AND (%s::integer IS NULL OR r.result_no < %s)
               ORDER BY r.result_no DESC LIMIT %s""",
            (cid, before, before, limit + 1),
        ).fetchall()
        next_cursor = (
            f"{cid}:{rows[limit - 1]['result_no']}" if len(rows) > limit else None
        )
        items = rows[:limit]
        for row in items:
            row["label"] = f"R{row.pop('result_no')}"
        return dict(
            **selection(conn, cid),
            pending_search=pending,
            items=items,
            next_cursor=next_cursor,
        )
