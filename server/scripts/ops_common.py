"""Shared, secret-safe helpers for LifeLog operational drills."""

import hashlib
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlparse


def postgres_environment(database_url: str) -> tuple[dict[str, str], str]:
    normalized = database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    parsed = urlparse(normalized)
    if parsed.scheme not in {"postgresql", "postgres"} or not parsed.hostname or not parsed.path.strip("/"):
        raise ValueError("DATABASE_URL must identify a PostgreSQL database")
    environment = os.environ.copy()
    environment.update(
        {
            "PGHOST": parsed.hostname,
            "PGPORT": str(parsed.port or 5432),
            "PGUSER": unquote(parsed.username or ""),
            "PGDATABASE": unquote(parsed.path.strip("/")),
        }
    )
    if parsed.password is not None:
        environment["PGPASSWORD"] = unquote(parsed.password)
    return environment, environment["PGDATABASE"]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def postgres_server_major(environment: dict[str, str]) -> int:
    psql = os.environ.get("PG_PSQL_BIN", "psql")
    result = subprocess.run(
        [psql, "--no-psqlrc", "--tuples-only", "--no-align", "--command", "SHOW server_version_num"],
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
    return int(result.stdout.strip()) // 10000


def require_matching_postgres_client(binary: str, environment: dict[str, str]) -> None:
    result = subprocess.run(
        [binary, "--version"],
        check=True,
        capture_output=True,
        text=True,
    )
    match = re.search(r"PostgreSQL\)?\s+(\d+)", result.stdout)
    if match is None:
        raise RuntimeError(f"Could not determine PostgreSQL client version from {binary}")
    client_major = int(match.group(1))
    server_major = postgres_server_major(environment)
    if client_major != server_major:
        raise RuntimeError(
            f"{binary} major version {client_major} does not match PostgreSQL server major "
            f"version {server_major}; set the matching client binary explicitly"
        )
