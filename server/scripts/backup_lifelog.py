"""Create a checksum-verifiable PostgreSQL + storage LifeLog backup bundle."""

import argparse
import json
import os
import subprocess
import tarfile
from datetime import UTC, datetime
from pathlib import Path

from scripts.ops_common import postgres_environment, require_matching_postgres_client, sha256_file


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path, help="New backup bundle directory")
    parser.add_argument("--storage", type=Path, default=Path("storage"))
    arguments = parser.parse_args()
    output = arguments.output.resolve()
    storage = arguments.storage.resolve()
    if output.exists():
        raise SystemExit(f"Refusing to overwrite existing backup path: {output}")
    if output == storage or storage in output.parents:
        raise SystemExit("Backup output must not be inside the live storage directory")
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise SystemExit("DATABASE_URL is required")
    pg_env, database_name = postgres_environment(database_url)
    pg_dump = os.environ.get("PG_DUMP_BIN", "pg_dump")
    require_matching_postgres_client(pg_dump, pg_env)
    output.mkdir(parents=True)
    database_dump = output / "database.dump"
    storage_archive = output / "storage.tar.gz"
    try:
        subprocess.run(
            [pg_dump, "--format=custom", "--no-owner", "--file", str(database_dump)],
            env=pg_env,
            check=True,
        )
        with tarfile.open(storage_archive, "w:gz") as archive:
            if storage.exists():
                for path in sorted(storage.rglob("*")):
                    if path.is_symlink():
                        raise RuntimeError(f"Storage backup refuses symbolic link: {path}")
                    archive.add(path, arcname=path.relative_to(storage), recursive=False)
        manifest = {
            "format": "lifelog-backup-v1",
            "created_at": datetime.now(UTC).isoformat(),
            "database_name": database_name,
            "files": {
                "database.dump": {"sha256": sha256_file(database_dump), "bytes": database_dump.stat().st_size},
                "storage.tar.gz": {"sha256": sha256_file(storage_archive), "bytes": storage_archive.stat().st_size},
            },
        }
        (output / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    except Exception:
        for path in output.iterdir():
            path.unlink(missing_ok=True)
        output.rmdir()
        raise
    print(f"Backup verified and written to {output}")


if __name__ == "__main__":
    main()
