"""Create a local pilot account from JSON on stdin, without logging secrets."""

import asyncio
import json
import sys

from sqlmodel import select

from app.core.database import async_session_factory, close_db
from app.core.security import hash_password
from app.models.auth import User


async def main() -> None:
    credentials = json.load(sys.stdin)
    username = credentials["username"]
    password = credentials["password"]
    if len(password) < 12:
        raise ValueError("Use a password with at least 12 characters")
    try:
        async with async_session_factory() as session:
            user = await session.scalar(select(User).where(User.username == username))
            if user is not None:
                raise ValueError("Account already exists; refusing to reset its password")
            session.add(User(username=username, hashed_password=hash_password(password), is_superuser=True))
            await session.commit()
        print(f"Pilot account {username} created")
    finally:
        await close_db()


if __name__ == "__main__":
    asyncio.run(main())
