import json
import os
import shutil
import tempfile
import uuid
import zipfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.database import get_session
from app.core.dependencies import get_current_superuser, get_current_user
from app.core.extension_utils import EXTENSIONS_DIR, sync_extensions_db
from app.core.logger import get_logger
from app.loader.contracts import validate_extension_manifest
from app.models.auth import User
from app.models.config import Extension
from app.services.source_secrets import redact_config

logger = get_logger(__name__)
router = APIRouter()


@router.get("/extensions")
async def list_extensions(
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    await sync_extensions_db(db_session)
    result = await db_session.execute(select(Extension).order_by(Extension.id))
    extensions = result.scalars().all()
    return [
        {
            **extension.model_dump(),
            "config": redact_config(extension.config or {}),
        }
        for extension in extensions
    ]


# Upload caps (finding 5): extensions run in-process, so the archive is
# code; bound its size/shape before anything touches disk beyond a
# private temp file, and never derive a filesystem path from the
# client-supplied filename (the old temp_{filename} in the CWD).
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_MEMBER_BYTES = 25 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_MEMBERS = 1000
MAX_MANIFEST_BYTES = 1024 * 1024


def _copy_capped(src, dst, cap: int) -> int:
    total = 0
    while chunk := src.read(1024 * 256):
        total += len(chunk)
        if total > cap:
            raise HTTPException(status_code=413, detail="Extension archive is too large")
        dst.write(chunk)
    return total


@router.post("/extensions/upload")
async def upload_extension(
    file: UploadFile = File(...),
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_superuser),
):
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Only .zip files are allowed")

    fd, temp_path = tempfile.mkstemp(prefix="lifelog-ext-", suffix=".zip")
    staging_dir: str | None = None
    try:
        with os.fdopen(fd, "wb") as buffer:
            _copy_capped(file.file, buffer, MAX_UPLOAD_BYTES)

        with zipfile.ZipFile(temp_path, "r") as zf:
            members = zf.infolist()
            if len(members) > MAX_MEMBERS:
                raise HTTPException(status_code=400, detail="Extension archive has too many files")
            if sum(m.file_size for m in members) > MAX_TOTAL_BYTES or any(
                m.file_size > MAX_MEMBER_BYTES for m in members
            ):
                raise HTTPException(status_code=413, detail="Extension archive is too large")

            names = zf.namelist()
            extract_subdir = None
            if "manifest.json" not in names:
                top_dirs = {n.split("/")[0] for n in names if "/" in n}
                if len(top_dirs) == 1:
                    sd = next(iter(top_dirs))
                    if f"{sd}/manifest.json" in names:
                        extract_subdir = sd
            manifest_name = f"{extract_subdir}/manifest.json" if extract_subdir else "manifest.json"
            if manifest_name not in names:
                raise HTTPException(status_code=400, detail="Extension archive has no manifest.json")
            with zf.open(manifest_name) as f:
                raw_manifest = f.read(MAX_MANIFEST_BYTES + 1)
            if len(raw_manifest) > MAX_MANIFEST_BYTES:
                raise HTTPException(status_code=400, detail="manifest.json is too large")
            manifest_data = json.loads(raw_manifest)

            parsed_manifest = validate_extension_manifest(manifest_data)
            ext_id = parsed_manifest.id  # pattern-validated dotted id, no separators

            extensions_root = Path(EXTENSIONS_DIR).resolve()
            extensions_root.mkdir(parents=True, exist_ok=True)
            target_dir = extensions_root / ext_id
            if target_dir.parent != extensions_root:
                raise HTTPException(status_code=400, detail="Invalid extension id")

            # Extract into staging first: a malformed/hostile archive
            # must not destroy the currently installed extension (the
            # old code rmtree'd the target before validating members).
            staging_dir = tempfile.mkdtemp(prefix=".upload-", dir=extensions_root)
            staging_root = Path(staging_dir).resolve()
            seen: set[str] = set()
            for member in members:
                if extract_subdir:
                    if not member.filename.startswith(f"{extract_subdir}/"):
                        continue
                    target_name = member.filename[len(extract_subdir) + 1:]
                    if not target_name:
                        continue
                else:
                    target_name = member.filename
                if (
                    not target_name
                    or target_name.startswith(("/", "\\"))
                    or "\\" in target_name
                    or ":" in target_name.split("/")[0]
                    or ".." in Path(target_name).parts
                ):
                    raise HTTPException(status_code=400, detail="Extension archive contains an unsafe path")
                if target_name in seen:
                    raise HTTPException(status_code=400, detail="Extension archive contains duplicate paths")
                seen.add(target_name)
                if not member.is_dir() and (member.external_attr >> 16) & 0o170000 == 0o120000:
                    raise HTTPException(status_code=400, detail="Extension archive may not contain symbolic links")

                target_path = staging_root / target_name
                if not target_path.resolve().is_relative_to(staging_root):
                    raise HTTPException(status_code=400, detail="Extension archive contains an unsafe path")
                if member.is_dir():
                    target_path.mkdir(parents=True, exist_ok=True)
                else:
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member) as src, open(target_path, "wb") as dst:
                        _copy_capped(src, dst, MAX_MEMBER_BYTES)

            # Atomic-ish swap: move old aside, staging into place, then
            # drop the old copy; restore on failure.
            backup_dir = extensions_root / f".backup-{uuid.uuid4().hex}"
            had_existing = target_dir.exists()
            if had_existing:
                os.replace(target_dir, backup_dir)
            try:
                os.replace(staging_dir, target_dir)
                staging_dir = None
            except Exception:
                if had_existing and backup_dir.exists() and not target_dir.exists():
                    os.replace(backup_dir, target_dir)
                raise
            if had_existing:
                shutil.rmtree(backup_dir, ignore_errors=True)

    except zipfile.BadZipFile:
        raise HTTPException(status_code=400, detail="Invalid zip file")
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid manifest.json")
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid extension manifest: {e}")
    except Exception:
        logger.exception("Upload error")
        raise HTTPException(status_code=500, detail="Extension upload failed")
    finally:
        if staging_dir and os.path.exists(staging_dir):
            shutil.rmtree(staging_dir, ignore_errors=True)
        if os.path.exists(temp_path):
            os.remove(temp_path)

    await sync_extensions_db(db_session)
    return {"message": f"Extension {ext_id} installed successfully"}
