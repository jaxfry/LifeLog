"""Local pilot controls. Run with: uv run --no-project python scripts/pilot.py COMMAND."""

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".pilot"
DOCKER = shutil.which("docker") or "/usr/local/bin/docker"
COMPOSE = [DOCKER, "compose", "--env-file", str(STATE / "config.env"), "-f", str(ROOT / "compose.pilot.yml")]


def compose(*arguments: str, **kwargs: object) -> subprocess.CompletedProcess:
    return subprocess.run([*COMPOSE, *arguments], cwd=ROOT, check=True, **kwargs)


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def reset() -> None:
    """Start a fresh pilot, preserving only configuration, login and backups."""
    storage = STATE / "storage"
    if storage.is_symlink():
        raise ValueError("Refusing to reset symlinked storage")
    # Validate credentials before destroying the old account/database.
    credentials = json.loads((STATE / "login.json").read_text())
    if not credentials.get("username") or len(credentials.get("password", "")) < 12:
        raise ValueError("Valid pilot login.json is required before reset")
    # Compose scopes volume removal to lifelog-pilot; stop every writer before
    # removing either the database, transport queue or content-addressed files.
    compose("down", "--volumes", "--remove-orphans")
    if storage.exists():
        shutil.rmtree(storage)
    storage.mkdir(mode=0o700)
    compose("up", "-d", "--build", "--wait", "--wait-timeout", "180")
    with (STATE / "login.json").open("rb") as handle:
        compose("exec", "-T", "server", "uv", "run", "--no-project", "python",
                "-m", "scripts.pilot_account", stdin=handle)
    print("Fresh LifeLog: http://127.0.0.1:18080 (existing pilot login)")


def backup(if_due: bool = False) -> Path | None:
    """Quiesce writers for a consistent database/storage pair; always resume."""
    bundles = sorted((STATE / "backups").glob("*/manifest.json"))
    if if_due and bundles and datetime.now(UTC) - datetime.fromisoformat(
        json.loads(bundles[-1].read_text())["created_at"]
    ) < timedelta(hours=24):
        return None
    running = compose("ps", "--services", "--filter", "status=running", capture_output=True, text=True).stdout.split()
    if "db" not in running:
        print("Pilot is stopped; backup will retry when it is running")
        return None
    writers = [service for service in ("web", "worker", "server") if service in running]
    bundle = STATE / "backups" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    bundle.mkdir(parents=True, mode=0o700)
    if writers:
        compose("stop", *writers)
    try:
        database = bundle / "database.dump"
        with database.open("wb") as handle:
            compose("exec", "-T", "db", "pg_dump", "-U", "lifelog", "-d", "lifelog_pilot",
                    "--format=custom", "--no-owner", stdout=handle)
        compose("exec", "-T", "redis", "redis-cli", "SAVE", stdout=subprocess.DEVNULL)
        compose("cp", "redis:/data/dump.rdb", str(bundle / "redis.rdb"), stdout=subprocess.DEVNULL)
        shutil.copy2(STATE / "config.env", bundle / "config.env")
        storage = bundle / "storage.tar.gz"
        # Keep the existing backup format (archive contents relative to storage).
        with tarfile.open(storage, "w:gz") as archive:
            for path in sorted((STATE / "storage").rglob("*")):
                if path.is_symlink():
                    raise ValueError("Storage backup refuses symbolic links")
                archive.add(path, arcname=path.relative_to(STATE / "storage"), recursive=False)
        manifest = {"format": "lifelog-backup-v1", "created_at": datetime.now(UTC).isoformat(),
                    "database_name": "lifelog_pilot", "files": {
                        path.name: {"sha256": digest(path), "bytes": path.stat().st_size}
                        for path in (database, storage, bundle / "redis.rdb", bundle / "config.env")}}
        (bundle / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        print(f"Backup complete: {bundle}")
        return bundle
    finally:
        if writers:
            compose("start", *reversed(writers))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["start", "stop", "restart", "status", "backup", "account", "reset"])
    parser.add_argument("--if-due", action="store_true")
    parser.add_argument("--yes", action="store_true", help="Confirm deletion for reset")
    args = parser.parse_args()
    os.umask(0o077)
    if args.command == "reset":
        if not args.yes:
            parser.error("reset deletes the pilot database, queues and stored files; pass --yes to proceed")
        reset()
    elif args.command == "start":
        compose("up", "-d", "--wait", "--wait-timeout", "180")
        print("LifeLog: http://127.0.0.1:18080")
    elif args.command == "stop":
        compose("stop")
    elif args.command == "restart":
        compose("stop")
        compose("up", "-d", "--wait", "--wait-timeout", "180")
    elif args.command == "status":
        compose("ps")
        backups = sorted((STATE / "backups").glob("*/manifest.json"))
        print(f"Latest backup: {backups[-1].parent if backups else 'none'}")
    elif args.command == "backup":
        backup(args.if_due)
    elif args.command == "account":
        with (STATE / "login.json").open("rb") as credentials:
            compose("exec", "-T", "server", "uv", "run", "--no-project", "python",
                    "-m", "scripts.pilot_account", stdin=credentials)


if __name__ == "__main__":
    os.umask(0o077)
    with (STATE / "control.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        main()
