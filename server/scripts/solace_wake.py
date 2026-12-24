"""Display one wake handoff. Requires only httpx and a scoped LifeLog token."""

import asyncio
import os
import sys

import httpx


async def wake(client: httpx.AsyncClient, token: str) -> str | None:
    response = await client.get("/api/v1/brief", params={"moment": "wake"},
                                headers={"Authorization": f"Bearer {token}"})
    response.raise_for_status()
    answer = response.json()["possible_answer"]
    if not answer:
        return None
    # Render note text as data. No assistant prompt, speech, action or local history.
    question, quote = (" ".join(answer[key].split()) for key in ("question", "quote"))
    return f'You asked “{question}”\nA later note might answer it. “{quote}”'


async def main() -> int:
    token = os.getenv("LIFELOG_BRIEF_TOKEN")
    url = httpx.URL(os.getenv("LIFELOG_URL", "http://127.0.0.1:8000"))
    if not token or not token.startswith("wake_"):
        sys.exit("Set LIFELOG_BRIEF_TOKEN to a wake grant.")
    if url.scheme != "https" and not (url.scheme == "http" and url.host in {"127.0.0.1", "localhost", "::1"}):
        sys.exit("Use HTTPS or a local LifeLog server.")
    async with httpx.AsyncClient(base_url=url, timeout=3, trust_env=False) as client:
        try:
            message = await wake(client, token)
        except httpx.HTTPStatusError as error:
            print(f"Brief unavailable (HTTP {error.response.status_code}).", file=sys.stderr)
            return 1
        except httpx.RequestError:
            print("LifeLog unavailable.", file=sys.stderr)
            return 1
        if message:
            print("".join(c for c in message if c.isprintable() or c == "\n"))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
