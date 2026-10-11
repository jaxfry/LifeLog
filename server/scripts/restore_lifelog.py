"""Restore a verified LifeLog backup, rolling storage back if PostgreSQL restore fails."""

import argparse
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from scripts.ops_common import postgres_environment, require_matching_postgres_client, sha256_file


def _verified_manifest(bundle: Path) -> dict:
    manifest = json.loads((bundle / "manifest.json").read_text())
    if manifest.get("format") != "lifelog-backup-v1":
        raise ValueError("Unsupported backup format")
    for name in ("database.dump", "storage.tar.gz"):
        path = bundle / name
        expected = manifest.get("files", {}).get(name, {}).get("sha256")
        if not path.is_file() or not expected or sha256_file(path) != expected:
            raise ValueError(f"Backup checksum failed for {name}")
    return manifest


def _extract_storage(archive_path: Path, destination: Path) -> None:
    with tarfile.open(archive_path, "r:gz") as archive:
        destination_root = destination.resolve()
        for member in archive.getmembers():
            candidate = (destination / member.name).resolve()
            if not candidate.is_relative_to(destination_root) or member.issym() or member.islnk():
                raise ValueError(f"Unsafe storage archive member: {member.name}")
        archive.extractall(destination, filter="data")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--storage", type=Path, default=Path("storage"))
    parser.add_argument("--confirm-database", required=True, help="Exact target database name")
    arguments = parser.parse_args()
    bundle = arguments.bundle.resolve()
    storage = arguments.storage.resolve()
    _verified_manifest(bundle)
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise SystemExit("DATABASE_URL is required")
    pg_env, database_name = postgres_environment(database_url)
    pg_restore = os.environ.get("PG_RESTORE_BIN", "pg_restore")
    require_matching_postgres_client(pg_restore, pg_env)
    if arguments.confirm_database != database_name:
        raise SystemExit("--confirm-database must exactly match the DATABASE_URL database name")

    storage.parent.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix="lifelog-restore-new-", dir=storage.parent))
    previous = storage.parent / f".{storage.name}.pre-restore"
    if previous.exists():
        raise SystemExit(f"Refusing restore while recovery directory exists: {previous}")
    _extract_storage(bundle / "storage.tar.gz", staged)
    moved_previous = False
    try:
        if storage.exists():
            storage.replace(previous)
            moved_previous = True
        staged.replace(storage)
        subprocess.run(
            [
                pg_restore,
                "--clean",
                "--if-exists",
                "--no-owner",
                "--single-transaction",
                "--dbname",
                database_name,
                str(bundle / "database.dump"),
            ],
            env=pg_env,
            check=True,
        )
    except Exception:
        if storage.exists():
            shutil.rmtree(storage)
        if moved_previous and previous.exists():
            previous.replace(storage)
        if staged.exists():
            shutil.rmtree(staged)
        raise
    if previous.exists():
        shutil.rmtree(previous)
    print(f"Restore completed for database {database_name} and storage {storage}")


if __name__ == "__main__":
    main()
