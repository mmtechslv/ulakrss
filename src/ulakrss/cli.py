"""Admin & local development CLI (`python -m ulakrss.cli`)."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence

from sqlalchemy import select, text

from ulakrss.config import Settings, get_settings
from ulakrss.core.security import generate_pat
from ulakrss.db.models import User, UserAPIToken, utcnow
from ulakrss.db.session import DatabaseManager

DEFAULT_DEV_SCOPES = ["feeds:read", "feeds:write", "ai:read", "ai:write", "mcp"]


async def wait_for_database(
    *,
    settings: Settings | None = None,
    retries: int = 30,
    delay_seconds: float = 1.0,
) -> bool:
    """Wait until the configured SQLite or PostgreSQL database responds to SELECT 1."""
    cfg = settings or get_settings()
    db = DatabaseManager(cfg)
    try:
        for attempt in range(1, retries + 1):
            try:
                async with db.session_factory() as session:
                    await session.execute(text("SELECT 1"))
                return True
            except Exception as exc:
                if attempt == retries:
                    print(f"Database not ready after {retries} attempts: {exc}", file=sys.stderr)
                    return False
                await asyncio.sleep(delay_seconds)
        return False
    finally:
        await db.dispose()


async def bootstrap_dev_user(
    *,
    email: str = "dev@localhost",
    display_name: str = "Local Dev",
    token_name: str = "Local Dev PAT",
    scopes: list[str] | None = None,
    settings: Settings | None = None,
) -> tuple[User, str]:
    """Create or reuse a local dev user and mint a Personal Access Token for testing."""
    cfg = settings or get_settings()
    db = DatabaseManager(cfg)
    try:
        async with db.session_factory() as session:
            stmt = select(User).where(
                User.oidc_issuer == "local://dev",
                User.oidc_sub == email,
            )
            user = (await session.execute(stmt)).scalar_one_or_none()
            if user is None:
                user = User(
                    oidc_issuer="local://dev",
                    oidc_sub=email,
                    email=email,
                    display_name=display_name,
                    role="main_admin",
                    last_login_at=utcnow(),
                )
                session.add(user)
                await session.flush()

            raw_token, token_hash = generate_pat()
            pat = UserAPIToken(
                user_id=user.id,
                name=token_name,
                token_hash=token_hash,
                scopes=sorted(set(scopes or DEFAULT_DEV_SCOPES)),
            )
            session.add(pat)
            await session.commit()
            await session.refresh(user)
            return user, raw_token
    finally:
        await db.dispose()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m ulakrss.cli")
    subparsers = parser.add_subparsers(dest="command", required=True)

    wait_p = subparsers.add_parser("wait-for-db", help="Wait for DB connectivity before migrating.")
    wait_p.add_argument("--retries", type=int, default=30)
    wait_p.add_argument("--delay", type=float, default=1.0)

    boot_p = subparsers.add_parser(
        "bootstrap-dev-user",
        help="Create a local user and print a Personal Access Token for local testing.",
    )
    boot_p.add_argument("--email", default="dev@localhost")
    boot_p.add_argument("--name", default="Local Dev")
    boot_p.add_argument("--token-name", default="Local Dev PAT")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.command == "wait-for-db":
        ok = asyncio.run(wait_for_database(retries=args.retries, delay_seconds=args.delay))
        return 0 if ok else 1

    if args.command == "bootstrap-dev-user":
        user, raw_token = asyncio.run(
            bootstrap_dev_user(
                email=args.email,
                display_name=args.name,
                token_name=args.token_name,
            )
        )
        print(f"User ready: {user.display_name} <{user.email}> (id={user.id})")
        print(f"PAT (save now, shown once): {raw_token}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
