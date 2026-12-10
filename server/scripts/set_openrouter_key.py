"""Store the OpenRouter API key in the repository ``.env`` file.

Usage:
    uv run scripts/set_openrouter_key.py sk-or-v1-...
    uv run scripts/set_openrouter_key.py            # prompts without echo
"""

import argparse
import getpass
import os
import sys
from pathlib import Path

import httpx

ROOT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
KEY_VARIABLE = "OPENROUTER_API_KEY"
KEY_URL = "https://openrouter.ai/api/v1/key"


def update_env_file(path: Path, key: str) -> None:
    """Replace the key in place without disturbing other settings."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    replacement = f"{KEY_VARIABLE}={key}"
    for index, line in enumerate(lines):
        if line.strip().startswith(f"{KEY_VARIABLE}="):
            lines[index] = replacement
            break
    else:
        lines.append(replacement)
    contents = "\n".join(lines).rstrip("\n") + "\n"
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(contents, encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def verify_key(key: str, base_url: str) -> str | None:
    """Return a human-readable failure, or ``None`` when OpenRouter accepts the key."""
    try:
        response = httpx.get(
            f"{base_url.rstrip('/')}/key",
            headers={"Authorization": f"Bearer {key}"},
            timeout=10.0,
        )
    except httpx.HTTPError as exc:
        return f"could not reach OpenRouter ({exc})"
    if response.status_code != 200:
        return f"OpenRouter rejected the key (HTTP {response.status_code})"
    data = response.json().get("data", {})
    limit = data.get("limit")
    spent = data.get("usage") or 0
    message = f"verified key '{data.get('label') or 'unnamed'}'"
    if limit is None:
        message += " (no spending limit configured)"
    else:
        message += f" (${float(limit) - float(spent):.2f} remaining)"
    print(message)
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Set the OpenRouter API key in .env")
    parser.add_argument("key", nargs="?", help="OpenRouter key (omit to be prompted)")
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="save the key without checking it against OpenRouter",
    )
    args = parser.parse_args()

    key = (args.key or getpass.getpass("OpenRouter API key: ")).strip()
    if not key:
        print("No key provided; nothing changed.", file=sys.stderr)
        return 1
    if not key.startswith("sk-or-"):
        print(
            "Warning: OpenRouter keys normally start with 'sk-or-v1-'. Saving anyway.",
            file=sys.stderr,
        )

    update_env_file(ROOT_ENV_FILE, key)
    print(f"Saved {KEY_VARIABLE} to {ROOT_ENV_FILE}")

    if not args.no_verify:
        base_url = os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
        problem = verify_key(key, base_url)
        if problem:
            print(f"Warning: {problem}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
