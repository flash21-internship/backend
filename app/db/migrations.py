"""Run only explicitly registered B migrations, in dependency order."""

from pathlib import Path

from app.db.connection import connect

DIRECTORY = Path(__file__).parents[1] / "migrations"
MIGRATIONS = (
    "001_auth.sql",
    "002_conversations.sql",
    "003_first_search.sql",
    "004_result_source.sql",
    "005_result_history.sql",
)


class MigrationError(Exception):
    pass


def migrate():
    with connect(MigrationError) as conn:
        for name in MIGRATIONS:
            conn.execute((DIRECTORY / name).read_text(encoding="utf-8"))
