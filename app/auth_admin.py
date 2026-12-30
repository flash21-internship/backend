"""Explicit database provisioning, never invoked by API startup."""

import argparse
from getpass import getpass

from app.auth.postgres import AuthUnavailable, create_user
from app.db.migrations import MigrationError, migrate


def main():
    parser = argparse.ArgumentParser()
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("migrate")
    user = actions.add_parser("create-user")
    user.add_argument("username")
    user.add_argument("display_name")
    args = parser.parse_args()
    try:
        if args.action == "migrate":
            migrate()
        else:
            password = getpass("Password: ")
            if password != getpass("Confirm password: "):
                parser.error("Passwords do not match")
            create_user(args.username, args.display_name, password)
    except (AuthUnavailable, MigrationError, ValueError):
        parser.error(
            "Check database connectivity, schema, permissions and unique user details."
        )


if __name__ == "__main__":
    main()
