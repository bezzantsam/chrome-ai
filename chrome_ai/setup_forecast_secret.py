"""Set the scoped Chrome-AI writer credential directly into GitHub Actions Secrets.

Run on your Mac after rotating the previously shared postgres password:
  python -m chrome_ai.setup_forecast_secret

This script never prints/writes a password or a complete URI to disk. It checks
that GitHub CLI is authenticated, prompts invisibly for the NEW postgres admin
password, sets a random new credential for the *limited* DB writer role, verifies
the writer connection, then pipes the URI directly into GitHub CLI secret set.
"""
from __future__ import annotations

import getpass
import secrets
import shutil
import subprocess
from urllib.parse import quote

from .cloud_automation import (
    ENV_NAME, MODEL_SHA, POOLER_HOST, PROJECT_REF, WRITER_ROLE,
    read_frozen_model, validate_writer_connection,
)


def pooler_uri(role: str, password: str) -> str:
    """Encode even reserved password characters; no embedded secrets in source."""
    return (
        f"postgresql://{role}.{PROJECT_REF}:{quote(password, safe='')}"
        f"@{POOLER_HOST}:5432/postgres?sslmode=require"
    )


def main() -> None:
    if shutil.which("gh") is None:
        raise SystemExit("GitHub CLI is required. Install with: brew install gh")
    probe = subprocess.run(
        ["gh", "auth", "status"], capture_output=True, text=True, check=False,
    )
    if probe.returncode:
        raise SystemExit("Authenticate GitHub CLI first: gh auth login")
    print("No credentials will be printed or saved locally.")
    print("Use ONLY the NEW rotated Supabase database password.")
    admin_password = getpass.getpass("Rotated Supabase postgres password: ")
    from psycopg import connect, sql

    admin_uri = pooler_uri("postgres", admin_password)
    scoped_password = secrets.token_urlsafe(48)
    scoped_uri = pooler_uri(WRITER_ROLE, scoped_password)
    validate_writer_connection(scoped_uri)

    with connect(admin_uri, connect_timeout=15) as conn:
        role = conn.execute(
            "select rolcanlogin, rolbypassrls, rolsuper "
            "from pg_roles where rolname = %s", (WRITER_ROLE,)
        ).fetchone()
        if role is None or role[1] or role[2]:
            raise RuntimeError("Expected scoped non-superuser writer role missing")
        if not conn.execute(
            "select 1 from chrome_ai.project_identity where project_ref = %s",
            (PROJECT_REF,),
        ).fetchone():
            raise RuntimeError("Incorrect Chrome-AI project identity")
        conn.execute(
            sql.SQL("alter role {} with login password {}").format(
                sql.Identifier(WRITER_ROLE), sql.Literal(scoped_password)
            )
        )
    try:
        # Confirm BOTH the dedicated password and the pinned model in the real DB.
        with connect(scoped_uri, connect_timeout=15) as writer:
            blob = read_frozen_model(writer)
            if not blob:
                raise RuntimeError("Frozen original model is unavailable")
        result = subprocess.run(
            ["gh", "secret", "set", ENV_NAME,
             "--repo", "bezzantsam/chrome-ai"],
            input=scoped_uri, capture_output=True, text=True, check=False,
        )
        if result.returncode:
            raise RuntimeError(
                "GitHub secret write failed. Re-authenticate gh with repository "
                "secrets access; then rerun this script."
            )
    except Exception:
        # Ensure GitHub cannot use an unproven or unsaved credential.
        with connect(admin_uri, connect_timeout=15) as admin:
            admin.execute(
                sql.SQL("alter role {} nologin").format(
                    sql.Identifier(WRITER_ROLE)
                )
            )
        raise
    print(f"SUCCESS: GitHub Actions secret {ENV_NAME} securely configured.")
    print(f"Frozen model verified: {MODEL_SHA}")
    print("No forecasts were issued or changed. Do not add secrets to .env or git.")


if __name__ == "__main__":
    main()
