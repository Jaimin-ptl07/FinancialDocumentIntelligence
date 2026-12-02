"""Write observability/.env for the `fdi-obs` Langfuse stack (O3, ADR-0024).

Generates every secret the stack needs -- store passwords, Langfuse's salt,
encryption key and session secret, the `fdi` project's API keys and the
admin's password -- and prints the three lines the APPLICATION's .env needs
to export to it. Standard library only; run it once:

    python scripts/obs_init_env.py --admin-email you@example.com

It never overwrites an existing observability/.env (pass --force to rotate
everything, which also orphans the existing Langfuse data's encryption).
The file is git-ignored: it holds the keys to Invitee questions and Report
text.
"""

from __future__ import annotations

import argparse
import secrets
import sys
import uuid
from pathlib import Path

ENV_PATH = Path(__file__).resolve().parent.parent / "observability" / ".env"


def _token(n: int = 24) -> str:
    return secrets.token_urlsafe(n)


def build(admin_email: str) -> tuple[str, dict[str, str]]:
    keys = {
        "LANGFUSE_PUBLIC_KEY": f"pk-lf-{uuid.uuid4()}",
        "LANGFUSE_SECRET_KEY": f"sk-lf-{uuid.uuid4()}",
    }
    values = {
        "OBS_POSTGRES_PASSWORD": _token(),
        "OBS_CLICKHOUSE_PASSWORD": _token(),
        "OBS_MINIO_PASSWORD": _token(),
        "OBS_REDIS_PASSWORD": _token(),
        "LANGFUSE_SALT": _token(),
        "LANGFUSE_ENCRYPTION_KEY": secrets.token_hex(32),
        "LANGFUSE_NEXTAUTH_SECRET": _token(32),
        **keys,
        "LANGFUSE_ADMIN_EMAIL": admin_email,
        "LANGFUSE_ADMIN_PASSWORD": _token(18),
    }
    body = ("# fdi-obs secrets, written by scripts/obs_init_env.py. NEVER commit.\n"
            + "".join(f"{k}={v}\n" for k, v in values.items()))
    return body, keys


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--admin-email", required=True, help="the Langfuse admin's login")
    parser.add_argument("--force", action="store_true", help="overwrite an existing file")
    args = parser.parse_args(argv)
    if ENV_PATH.exists() and not args.force:
        print(f"{ENV_PATH} exists; leaving it alone (use --force to rotate everything)")
        return 1
    body, keys = build(args.admin_email)
    ENV_PATH.write_text(body, encoding="utf-8")
    print(f"wrote {ENV_PATH}")
    print("\nAdd to the application's .env (repo root):")
    print("FDI_LANGFUSE_HOST=http://langfuse-web:3000")
    print(f"FDI_LANGFUSE_PUBLIC_KEY={keys['LANGFUSE_PUBLIC_KEY']}")
    print(f"FDI_LANGFUSE_SECRET_KEY={keys['LANGFUSE_SECRET_KEY']}")
    print("\nThe admin password is LANGFUSE_ADMIN_PASSWORD in that file.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
