"""
Bootstrap script: create a platform-admin API token directly in the DB.

Runs inside the API container (has access to the database).
Also creates a platform_admin Membership so the token passes RBAC checks.

Usage:
    python scripts/create_token.py [--name NAME] [--user-id USER_ID]

Outputs the raw token to stdout (only line). All other messages go to stderr.
"""

import argparse
import sys

# Ensure app package is importable (container cwd is /app)
sys.path.insert(0, "/app")

from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.services import bootstrap


def create_admin_token(
    name: str = "Bootstrap Admin Token",
    user_id: str = "bootstrap-admin",
) -> str:
    """Create a platform-admin API token with matching Membership.

    Returns the raw token string (shown only once).
    """
    db: Session = SessionLocal()
    try:
        raw_token = bootstrap.create_admin_token(db, name=name, user_id=user_id)
        print(f"Token created: {name}", file=sys.stderr)
        print(f"  Prefix: {raw_token[:16]}...", file=sys.stderr)
        print(f"  User:   {user_id}", file=sys.stderr)
        print("  Scope:  platform_admin", file=sys.stderr)
    finally:
        db.close()
    return raw_token


def main():
    parser = argparse.ArgumentParser(description="Create a bootstrap admin API token")
    parser.add_argument(
        "--name",
        default="Bootstrap Admin Token",
        help="Token display name (default: Bootstrap Admin Token)",
    )
    parser.add_argument(
        "--user-id",
        default="bootstrap-admin",
        help="User ID to assign the token to (default: bootstrap-admin)",
    )
    args = parser.parse_args()

    raw_token = create_admin_token(name=args.name, user_id=args.user_id)
    # Print only the raw token to stdout (for piping / capture)
    print(raw_token)


if __name__ == "__main__":
    main()
