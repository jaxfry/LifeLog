"""Small lifecycle boundaries for explicitly composed first-party life areas.

The empty configuration is a fully functioning core. There is no plugin loader,
domain database access or domain name in this module.
"""

import uuid
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.captures import Capture
from app.models.files import Commitment, FileAttachment
from app.models.ingest import Event, RawLog


@dataclass
class NoteContext:
    key: str = "general"
    timezone: str | None = None
    task_cue: bool = False
    data: dict = field(default_factory=dict)


class CaptureObserver(Protocol):
    async def validate(self, session: AsyncSession, user: User, hints: dict) -> None: ...
    async def saved(self, session: AsyncSession, capture: Capture) -> None: ...
    async def changed(self, session: AsyncSession, capture: Capture) -> None: ...
    async def note_context(self, session: AsyncSession, capture: Capture, text: str) -> NoteContext | None: ...
    async def attach_task(
        self, session: AsyncSession, capture: Capture, commitment: Commitment, context: NoteContext,
    ) -> None: ...
    async def process_event(self, session: AsyncSession, event: Event, raw: RawLog) -> None: ...
    async def enrich_artifact(
        self, session: AsyncSession, attachment: FileAttachment, capture: Capture | None, version: int,
    ) -> None: ...
    async def recap(self, session: AsyncSession, capture: Capture | None) -> None: ...
    async def erase(
        self, session: AsyncSession, capture: Capture, span_ids: set[uuid.UUID], commitment_ids: set[uuid.UUID],
    ) -> dict[str, set[uuid.UUID]]: ...


observers: tuple[CaptureObserver, ...] = ()


async def note_context(session: AsyncSession, capture: Capture, text: str) -> NoteContext:
    for observer in observers:
        context = await observer.note_context(session, capture, text)
        if context is not None:
            return context
    return NoteContext()


async def attach_task(
    session: AsyncSession, capture: Capture, commitment: Commitment, context: NoteContext,
) -> None:
    for observer in observers:
        await observer.attach_task(session, capture, commitment, context)
