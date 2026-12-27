"""
Local Caching for the Daemon.
Uses SQLite to store events before they are sent to the central server.
"""
import base64
import hashlib
import os
import sqlite3
import logging
import json
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional

from cryptography.fernet import Fernet, InvalidToken

from . import config

log = logging.getLogger(__name__)

DB_PATH = config.LOCAL_CACHE_DB_PATH
TABLE_NAME = "event_cache"


def _enforce_owner_only_permissions(file_path: str) -> None:
    """Enforces 0o600 owner-only permissions on a file when supported."""
    if not file_path or file_path == ":memory:":
        return
    if os.path.exists(file_path):
        try:
            os.chmod(file_path, 0o600)
        except OSError as exc:
            log.warning("Could not set 0600 permissions on %s: %s", file_path, exc)


def _derive_fernet_key(raw_key: str) -> bytes:
    """Returns a valid Fernet key from a raw Fernet key string or arbitrary secret."""
    key_bytes = raw_key.strip().encode("utf-8")
    try:
        Fernet(key_bytes)
        return key_bytes
    except (ValueError, TypeError):
        return base64.urlsafe_b64encode(hashlib.sha256(key_bytes).digest())


def _get_cache_key_path() -> str:
    env_key_path = os.getenv("LOCAL_CACHE_KEY_PATH") or config.LOCAL_CACHE_KEY_PATH
    if env_key_path:
        return env_key_path
    return f"{DB_PATH}.key"


def _get_fernet() -> Fernet:
    """Loads or generates the Fernet cipher used to encrypt cached event payloads."""
    env_key = os.getenv("LOCAL_CACHE_ENCRYPTION_KEY") or config.LOCAL_CACHE_ENCRYPTION_KEY
    if env_key:
        return Fernet(_derive_fernet_key(env_key))

    key_path = _get_cache_key_path()
    if os.path.exists(key_path):
        _enforce_owner_only_permissions(key_path)
        with open(key_path, "rb") as fh:
            key_bytes = fh.read().strip()
        return Fernet(key_bytes)

    key_bytes = Fernet.generate_key()
    parent_dir = os.path.dirname(os.path.abspath(key_path))
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    fd = os.open(key_path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        os.write(fd, key_bytes)
    finally:
        os.close(fd)
    _enforce_owner_only_permissions(key_path)
    return Fernet(key_bytes)


def _encrypt_payload(data: Dict[str, Any]) -> str:
    serialized = json.dumps(data).encode("utf-8")
    return _get_fernet().encrypt(serialized).decode("utf-8")


def _decrypt_payload(encrypted_data: str) -> Dict[str, Any]:
    decrypted = _get_fernet().decrypt(encrypted_data.encode("utf-8"))
    return json.loads(decrypted.decode("utf-8"))

def get_db_connection():
    """Establishes a connection to the SQLite database."""
    conn = sqlite3.connect(DB_PATH, detect_types=sqlite3.PARSE_DECLTYPES | sqlite3.PARSE_COLNAMES)
    conn.row_factory = sqlite3.Row # Access columns by name
    return conn

def initialize_cache():
    """
    Initializes the event cache database and table if they don't exist.
    """
    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(f"""
                CREATE TABLE IF NOT EXISTS {TABLE_NAME} (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_hash TEXT UNIQUE NOT NULL, -- To prevent duplicate entries if re-collected
                    timestamp TEXT NOT NULL,         -- ISO 8601 format, UTC
                    event_type TEXT NOT NULL,        -- e.g., 'window_activity', 'afk'
                    source TEXT NOT NULL,            -- e.g., 'activitywatch'
                    device_id TEXT NOT NULL,
                    data TEXT NOT NULL,              -- JSON string of the event payload
                    added_at TEXT NOT NULL,          -- Timestamp when added to cache
                    send_attempts INTEGER DEFAULT 0,
                    last_send_attempt_at TEXT NULL
                )
            """)
            # Add indexes for faster querying
            cursor.execute(f"CREATE INDEX IF NOT EXISTS idx_event_hash ON {TABLE_NAME} (event_hash)")
            cursor.execute(f"CREATE INDEX IF NOT EXISTS idx_timestamp ON {TABLE_NAME} (timestamp)")
            cursor.execute(f"CREATE INDEX IF NOT EXISTS idx_added_at ON {TABLE_NAME} (added_at)")
            conn.commit()
        _enforce_owner_only_permissions(DB_PATH)
        log.info(f"Event cache initialized successfully at {DB_PATH}")
    except sqlite3.Error as e:
        log.error(f"Error initializing event cache: {e}", exc_info=True)
        raise

def add_event_to_cache(event: Dict[str, Any]) -> bool:
    """
    Adds a single event to the local cache.
    The event dictionary should include:
    - event_hash (str): A unique hash for the event.
    - timestamp (datetime): The original event timestamp (will be stored as ISO string in UTC).
    - event_type (str): Type of the event.
    - source (str): Source of the event.
    - device_id (str): ID of the device generating the event.
    - data (dict): The actual event payload.

    Returns True if the event was added, False if it was a duplicate or an error occurred.
    """
    if not all(k in event for k in ["event_hash", "timestamp", "event_type", "source", "device_id", "data"]):
        log.error(f"Event missing required keys: {event.keys()}")
        return False

    now_utc_iso = datetime.now(timezone.utc).isoformat()
    event_timestamp_iso = event["timestamp"].isoformat() if isinstance(event["timestamp"], datetime) else event["timestamp"]

    try:
        encrypted_data = _encrypt_payload(event["data"])
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(f"""
                INSERT INTO {TABLE_NAME} (event_hash, timestamp, event_type, source, device_id, data, added_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                event["event_hash"],
                event_timestamp_iso,
                event["event_type"],
                event["source"],
                event["device_id"],
                encrypted_data,
                now_utc_iso
            ))
            conn.commit()
            _enforce_owner_only_permissions(DB_PATH)
            log.debug(f"Event {event['event_hash']} added to encrypted cache.")
            return True
    except sqlite3.IntegrityError:
        log.debug(f"Event {event['event_hash']} already exists in cache. Skipping.")
        return False
    except sqlite3.Error as e:
        log.error(f"Error adding event {event.get('event_hash', 'N/A')} to cache: {e}", exc_info=True)
        return False
    except json.JSONDecodeError as e:
        log.error(f"Error serializing event data for {event.get('event_hash', 'N/A')}: {e}", exc_info=True)
        return False

def get_batched_events(limit: int = config.MAX_BATCH_SIZE) -> List[Dict[str, Any]]:
    """
    Retrieves a batch of events from the cache, prioritizing older ones.
    Marks them as attempted.
    """
    events_to_send = []
    ids_to_update = []
    now_utc_iso = datetime.now(timezone.utc).isoformat()

    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            # Select events that haven't been attempted too many times
            # Prioritize older events (by added_at)
            cursor.execute(f"""
                SELECT id, event_hash, timestamp, event_type, source, device_id, data, send_attempts
                FROM {TABLE_NAME}
                ORDER BY added_at ASC
                LIMIT ?
            """, (limit,))
            
            rows = cursor.fetchall()
            if not rows:
                return []

            for row in rows:
                try:
                    event_data = _decrypt_payload(row["data"])
                    events_to_send.append({
                        "cache_id": row["id"], # Internal ID for deletion/update
                        "event_hash": row["event_hash"],
                        "timestamp": row["timestamp"], # Already ISO string
                        "event_type": row["event_type"],
                        "source": row["source"],
                        "device_id": row["device_id"],
                        "data": event_data
                    })
                    ids_to_update.append(row["id"])
                except (InvalidToken, json.JSONDecodeError, ValueError) as e:
                    log.error(f"Error decrypting or decoding payload for event ID {row['id']} from cache: {e}")
                    # Potentially mark this event as problematic or skip
                    continue
            
            if ids_to_update:
                # Mark these events as having an attempt
                update_query = f"""
                    UPDATE {TABLE_NAME}
                    SET send_attempts = send_attempts + 1,
                        last_send_attempt_at = ?
                    WHERE id IN ({','.join('?' for _ in ids_to_update)})
                """
                cursor.execute(update_query, [now_utc_iso] + ids_to_update)
                conn.commit()
                log.info(f"Retrieved {len(events_to_send)} events for batching. Marked {len(ids_to_update)} events as attempted.")

    except sqlite3.Error as e:
        log.error(f"Error retrieving batched events: {e}", exc_info=True)
        return [] # Return empty list on error to prevent processing partial/stale data
    
    return events_to_send

def delete_events_from_cache(event_cache_ids: List[int]) -> bool:
    """
    Deletes events from the cache by their internal cache IDs.
    Typically called after successful transmission to the server.
    """
    if not event_cache_ids:
        return True # Nothing to delete

    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            placeholders = ','.join('?' for _ in event_cache_ids)
            cursor.execute(f"DELETE FROM {TABLE_NAME} WHERE id IN ({placeholders})", event_cache_ids)
            conn.commit()
            log.info(f"Successfully deleted {cursor.rowcount} events from cache with IDs: {event_cache_ids}")
            return True
    except sqlite3.Error as e:
        log.error(f"Error deleting events from cache: {e}", exc_info=True)
        return False

def get_cache_size() -> int:
    """Returns the total number of events currently in the cache."""
    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(f"SELECT COUNT(id) FROM {TABLE_NAME}")
            count = cursor.fetchone()[0]
            return count if count is not None else 0
    except sqlite3.Error as e:
        log.error(f"Error getting cache size: {e}", exc_info=True)
        return -1 # Indicate error

# Call initialize_cache() explicitly during daemon startup before using the cache.