"""B API transactions. The caller chooses the error exposed by its domain."""

from contextlib import contextmanager

import psycopg
from psycopg.rows import tuple_row


@contextmanager
def connect(error: type[Exception], *, row_factory=tuple_row):
    try:
        with psycopg.connect(
            connect_timeout=3,
            options="-c statement_timeout=5000 -c timezone=UTC",
            row_factory=row_factory,
        ) as conn:
            yield conn
    except psycopg.Error:
        raise error from None
