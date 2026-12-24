"""Display one wake handoff. Supports both scoped wake grants (wake_*) and full client grants (llg_*)."""

import asyncio
import os
import sys
from zoneinfo import ZoneInfo

import httpx


def _local_iana_timezone() -> str | None:
    for candidate in (os.getenv("LIFELOG_TIMEZONE"), os.getenv("TZ")):
        if candidate:
            cleaned = candidate.lstrip(":").strip()
            try:
                ZoneInfo(cleaned)
                return cleaned
            except Exception:
                continue
    try:
        resolved = os.path.realpath("/etc/localtime")
        marker = "/zoneinfo/"
        if marker in resolved:
            candidate = resolved.split(marker, 1)[1]
            ZoneInfo(candidate)
            return candidate
    except Exception:
        pass
    return None


async def wake(client: httpx.AsyncClient, token: str, *, timezone: str | None = None) -> str | None:
    headers = {"Authorization": f"Bearer {token}"}
    if token.startswith("llg_"):
        params: dict[str, str] = {"moment": "wake"}
        tz = timezone or _local_iana_timezone()
        if tz:
            params["timezone"] = tz
        response = await client.get("/api/v1/clients/brief", params=params, headers=headers)
        response.raise_for_status()
        data = response.json()
        if data.get("silent"):
            return None
        highlights = [
            " ".join(str(line).split()) for line in (data.get("highlights") or []) if str(line).strip()
        ]
        if not highlights:
            return None
        return "\n".join(f"• {line}" for line in highlights)

    response = await client.get("/api/v1/brief", params={"moment": "wake"}, headers=headers)
    response.raise_for_status()
    answer = response.json()["possible_answer"]
    if not answer:
        return None
    # Render note text as data. No assistant prompt, speech, action or local history.
    question, quote = (" ".join(answer[key].split()) for key in ("question", "quote"))
    return f'You asked “{question}”\nA later note might answer it. “{quote}”'


async def main() -> int:
    token = os.getenv("LIFELOG_BRIEF_TOKEN") or os.getenv("LIFELOG_TOKEN")
    url = httpx.URL(os.getenv("LIFELOG_URL", "http://127.0.0.1:8000"))
    if not token or not (token.startswith("wake_") or token.startswith("llg_")):
        sys.exit("Set LIFELOG_BRIEF_TOKEN (wake_...) or LIFELOG_TOKEN (llg_...).")
    if url.scheme != "https" and not (url.scheme == "http" and url.host in {"127.0.0.1", "localhost", "::1"}):
        sys.exit("Use HTTPS or a local LifeLog server.")
    async with httpx.AsyncClient(base_url=url, timeout=5, trust_env=False) as client:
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
