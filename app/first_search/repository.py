"""Persistence for M1 criteria and results. Writers use the caller's locked transaction."""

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


def confirm(conn, cid, version, confirmed):
    conn.execute(
        "INSERT INTO app.criteria_versions(conversation_id,version,criteria) VALUES (%s,%s,%s)",
        (cid, version, Jsonb(confirmed.model_dump(mode="json"))),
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


def existing_result(conn, cid, criteria_version):
    row = conn.execute(
        "SELECT * FROM app.initial_results WHERE conversation_id=%s AND criteria_version=%s",
        (cid, criteria_version),
    ).fetchone()
    return row


def confirmed(conn, cid, criteria_version):
    saved = conn.execute(
        "SELECT criteria FROM app.criteria_versions WHERE conversation_id=%s AND version=%s",
        (cid, criteria_version),
    ).fetchone()["criteria"]
    return saved


def activate(conn, cid, criteria_version, version, matches, source):
    row = conn.execute(
        """
        INSERT INTO app.initial_results(conversation_id,criteria_version,candidate_version,matches,source)
        VALUES (%s,%s,%s,%s,%s) RETURNING *
    """,
        (
            cid,
            criteria_version,
            version,
            Jsonb(matches.model_dump(mode="json")),
            source,
        ),
    ).fetchone()
    conn.execute(
        "UPDATE app.conversations SET active_result_id=%s,candidate_version=%s WHERE id=%s",
        (row["id"], version, cid),
    )
    return row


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
            """
            SELECT r.* FROM app.initial_results r JOIN app.conversations c ON r.conversation_id=c.id
            WHERE r.id=%s AND c.id=%s AND c.user_id=%s
        """,
            (rid, cid, owner),
        ).fetchone()
        if not row:
            raise db.NotFound
        return row
