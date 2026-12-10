"""Provider-neutral layout and transcript normalization adapters."""

import asyncio
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.services.ai import transcribe_audio


async def extract_pdf_layout(
    path: Path,
) -> list[tuple[str, str, dict[str, Any]]]:
    """Preserve page geometry and reading order when PyMuPDF is available."""
    try:
        import pymupdf

        blocks: list[tuple[str, str, dict[str, Any]]] = []
        with pymupdf.open(path) as document:
            for page_number, page in enumerate(document, start=1):
                raw_blocks = sorted(page.get_text("blocks"), key=lambda block: (block[1], block[0]))
                for ordinal, block in enumerate(raw_blocks):
                    text = str(block[4]).strip()
                    if not text:
                        continue
                    x0, y0, x1, y1 = (float(value) for value in block[:4])
                    blocks.append(
                        (
                            text,
                            "document_text",
                            {
                                "page": page_number,
                                "bounding_box": {"x0": x0, "y0": y0, "x1": x1, "y1": y1},
                                "structural_path": f"page[{page_number}].block[{ordinal}]",
                                "parser": "pymupdf_layout",
                                "quality_state": "text_layer",
                            },
                        )
                    )
        return blocks
    except ImportError:
        from pypdf import PdfReader

        return [
            (
                (page.extract_text() or "").strip(),
                "document_text",
                {"page": number, "parser": "pypdf", "quality_state": "text_layer"},
            )
            for number, page in enumerate(PdfReader(path).pages, start=1)
            if (page.extract_text() or "").strip()
        ]


async def transcribe_media(
    path: Path, *, session: AsyncSession | None = None, owner_user_id: uuid.UUID | None = None,
    source_file_id: uuid.UUID | None = None,
) -> list[tuple[str, str, dict[str, Any]]]:
    """Return speaker/time-addressable transcript blocks when WhisperX is configured."""
    if settings.TRANSCRIPTION_BACKEND.casefold() == "whisperx":
        return await asyncio.to_thread(_transcribe_with_whisperx, path)
    text = await transcribe_audio(str(path), db_session=session, owner_user_id=owner_user_id,
                                  source_file_id=source_file_id)
    cleaned = text.strip()
    return [
        (
            cleaned or "[No intelligible speech was transcribed.]",
            "transcript" if cleaned else "transcription_status",
            {
                "start_seconds": 0.0,
                "parser": "provider_transcript",
                "quality_state": "unreviewed" if cleaned else "unusable",
                "speaker_alignment": "unavailable",
            },
        )
    ]


def _transcribe_with_whisperx(path: Path) -> list[tuple[str, str, dict[str, Any]]]:
    """Optional self-hosted WhisperX adapter; import only when explicitly enabled."""
    try:
        import whisperx
    except ImportError as exc:
        raise RuntimeError("WhisperX backend is enabled but whisperx is not installed") from exc
    model = whisperx.load_model(settings.WHISPERX_MODEL, settings.WHISPERX_DEVICE)
    result = model.transcribe(str(path))
    segments = result.get("segments") or []
    if settings.WHISPERX_DIARIZATION_TOKEN:
        try:
            diarizer = whisperx.DiarizationPipeline(
                use_auth_token=settings.WHISPERX_DIARIZATION_TOKEN,
                device=settings.WHISPERX_DEVICE,
            )
            diarization = diarizer(str(path))
            result = whisperx.assign_word_speakers(diarization, result)
            segments = result.get("segments") or segments
        except Exception:
            # A transcript is still usable if optional diarization is unavailable.
            pass
    return [
        (
            str(segment.get("text") or "").strip(),
            "transcript",
            {
                "start_seconds": float(segment.get("start") or 0.0),
                "end_seconds": float(segment.get("end") or 0.0),
                "speaker_label": segment.get("speaker"),
                "structural_path": f"segment[{index}]",
                "parser": "whisperx",
                "quality_state": "aligned",
                "speaker_alignment": "aligned" if segment.get("speaker") else "unlabeled",
            },
        )
        for index, segment in enumerate(segments)
        if str(segment.get("text") or "").strip()
    ]
