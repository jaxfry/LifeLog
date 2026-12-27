# central_server/processing_service/logic/project_resolver.py

import json
import logging
import uuid
from datetime import datetime
from typing import Optional, List, Dict, Any, Tuple, cast

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import flag_modified

from central_server.processing_service.db_models import (
    Project as ProjectOrm,
    ProjectAlias,
    ProjectSuggestion,
    SuggestionStatus,
    PGVECTOR_AVAILABLE,
)
from central_server.processing_service.logic.embeddings import get_embedding_service
from central_server.processing_service.logic.settings import settings as service_settings
from central_server.processing_service.models import TimelineEntry

logger = logging.getLogger(__name__)


def _to_float_list(embedding_val: Any) -> Optional[List[float]]:
    """Converts a database embedding value to a list of floats."""
    if embedding_val is None:
        return None
    
    if hasattr(embedding_val, 'tolist'):  # Handles numpy arrays
        return embedding_val.tolist()

    if isinstance(embedding_val, list):
        return embedding_val

    if isinstance(embedding_val, (bytes, bytearray)):
        try:
            return np.frombuffer(embedding_val, dtype=np.float32).tolist()
        except ValueError as e:
            logger.error(f"Could not convert bytes to embedding: {e}")
            return None
            
    logger.warning(f"Unhandled embedding type: {type(embedding_val)}")
    return None


def _parse_entry_duration_seconds(entry: Any) -> float:
    """Extracts duration in seconds from a TimelineEntry, JSON string, or dict."""
    if isinstance(entry, TimelineEntry):
        return max(0.0, (entry.end - entry.start).total_seconds())

    data: Optional[Dict[str, Any]] = None
    if isinstance(entry, str):
        try:
            parsed = json.loads(entry)
            if isinstance(parsed, dict):
                data = parsed
        except (ValueError, TypeError):
            return 0.0
    elif isinstance(entry, dict):
        data = entry

    if not data:
        return 0.0

    start_raw = data.get("start")
    end_raw = data.get("end")
    if not start_raw or not end_raw:
        return 0.0

    try:
        start_dt = (
            start_raw
            if isinstance(start_raw, datetime)
            else datetime.fromisoformat(str(start_raw).replace("Z", "+00:00"))
        )
        end_dt = (
            end_raw
            if isinstance(end_raw, datetime)
            else datetime.fromisoformat(str(end_raw).replace("Z", "+00:00"))
        )
        return max(0.0, (end_dt - start_dt).total_seconds())
    except (ValueError, TypeError):
        return 0.0


def compute_suggestion_confidence(entry_count: int, total_duration_seconds: float) -> float:
    """
    Computes a bounded [0.0, 1.0] confidence score from accumulated timeline entry
    count and total duration (in seconds).
    """
    if entry_count <= 0 or total_duration_seconds <= 0:
        return 0.0

    # Saturate count contribution at 5 entries and duration contribution at 2 hours (7200s)
    count_factor = min(entry_count / 5.0, 1.0)
    duration_factor = min(total_duration_seconds / 7200.0, 1.0)
    score = 0.20 + (0.35 * count_factor) + (0.40 * duration_factor)
    return round(min(max(score, 0.0), 1.0), 4)


def _summarize_entries(entries: List[Any]) -> Tuple[int, float]:
    """Returns (entry_count, total_duration_seconds) for a list of timeline entries."""
    total_duration = sum(_parse_entry_duration_seconds(entry) for entry in entries)
    return len(entries), total_duration


class ProjectResolver:
    """
    Resolves project names against existing projects and handles the creation
    and deduplication of new project suggestions.
    """
    def __init__(self, session: AsyncSession):
        self.session = session
        self.embedding_service = get_embedding_service()
        self.suggestion_similarity_threshold = service_settings.PROJECT_SIMILARITY_THRESHOLD
        self._project_cache: Dict[str, ProjectOrm] = {}

    async def get_project_by_name(self, name: str) -> Optional[ProjectOrm]:
        """Finds an approved project by its case-insensitive name or alias."""
        normalized_name = name.strip()
        if not normalized_name:
            return None

        cache_key = normalized_name.lower()
        if cache_key in self._project_cache:
            return self._project_cache[cache_key]

        stmt = select(ProjectOrm).where(
            func.lower(ProjectOrm.name) == cache_key,
            ProjectOrm.manual_creation == True,
        )
        result = await self.session.execute(stmt)
        project = result.scalar_one_or_none()

        if project is None:
            alias_stmt = (
                select(ProjectOrm)
                .join(ProjectAlias, ProjectAlias.project_id == ProjectOrm.id)
                .where(
                    func.lower(ProjectAlias.alias) == cache_key,
                    ProjectOrm.manual_creation == True,
                )
            )
            alias_result = await self.session.execute(alias_stmt)
            project = alias_result.scalar_one_or_none()

        if project:
            self._project_cache[cache_key] = project

        return project

    async def _is_rejected_suggestion(self, name: str) -> bool:
        """Checks whether a project name matches a previously rejected suggestion."""
        normalized_name = name.strip().lower()
        if not normalized_name:
            return False

        stmt = (
            select(ProjectSuggestion.id)
            .where(
                ProjectSuggestion.status == SuggestionStatus.REJECTED,
                func.lower(ProjectSuggestion.suggested_name) == normalized_name,
            )
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def handle_new_project_name(
        self,
        name: str,
        timeline_entries: List[TimelineEntry],
        timeline_entry_ids: Optional[List[uuid.UUID]] = None,
    ) -> Optional[uuid.UUID]:
        """
        Handles a project name proposed by the LLM.
        Returns the project_id if it matches an approved project or alias, otherwise None.
        """
        normalized_name = name.strip() if name else ""
        if not normalized_name:
            return None

        approved_project: Optional[ProjectOrm] = await self.get_project_by_name(normalized_name)
        if approved_project:
            return cast(uuid.UUID, approved_project.id)

        if await self._is_rejected_suggestion(normalized_name):
            logger.info(
                f"Project name '{normalized_name}' matches a previously rejected suggestion. Skipping."
            )
            return None

        if not self.embedding_service or not self.embedding_service.model:
            logger.warning("No embedding service available. Cannot process suggestion.")
            return None

        embedding = self.embedding_service.generate_project_embedding(normalized_name)
        if not embedding:
            logger.warning(f"Could not generate embedding for suggestion '{normalized_name}'.")
            return None

        similar_suggestion = await self._find_similar_pending_suggestion(embedding)

        if similar_suggestion:
            logger.info(
                f"New name '{normalized_name}' is similar to pending suggestion "
                f"'{similar_suggestion.suggested_name}'. Merging rationale."
            )
            await self._merge_suggestion_rationale(
                similar_suggestion,
                timeline_entries,
                timeline_entry_ids=timeline_entry_ids,
            )
        else:
            await self._create_suggestion(
                normalized_name,
                embedding,
                timeline_entries,
                timeline_entry_ids=timeline_entry_ids,
            )

        return None

    async def _find_similar_pending_suggestion(self, embedding: List[float]) -> Optional[ProjectSuggestion]:
        """Finds a pending suggestion that is semantically similar to the new name."""
        if not PGVECTOR_AVAILABLE:
            return None

        distance_threshold = 1.0 - self.suggestion_similarity_threshold
        distance_expr = ProjectSuggestion.embedding.cosine_distance(embedding)

        stmt = (
            select(ProjectSuggestion)
            .where(ProjectSuggestion.status == SuggestionStatus.PENDING)
            .where(ProjectSuggestion.embedding.is_not(None))
            .where(distance_expr <= distance_threshold)
            .order_by(distance_expr)
            .limit(1)
        )

        result = await self.session.execute(stmt)
        best_match = result.scalar_one_or_none()

        if best_match:
            best_match_embedding_list = _to_float_list(best_match.embedding)
            if best_match_embedding_list:
                similarity = self.embedding_service.compute_similarity(embedding, best_match_embedding_list)
                if similarity >= self.suggestion_similarity_threshold - 1e-6:
                    return best_match

        return None

    async def _create_suggestion(
        self,
        name: str,
        embedding: List[float],
        timeline_entries: List[TimelineEntry],
        timeline_entry_ids: Optional[List[uuid.UUID]] = None,
    ):
        """Creates a new project suggestion in the database."""
        logger.info(f"Creating new project suggestion: '{name}'")

        entry_count, total_duration_s = _summarize_entries(timeline_entries)
        confidence = compute_suggestion_confidence(entry_count, total_duration_s)

        entry_id_strs: List[str] = []
        for entry_id in timeline_entry_ids or []:
            entry_id_str = str(entry_id)
            if entry_id_str not in entry_id_strs:
                entry_id_strs.append(entry_id_str)

        rationale = {
            "timeline_entry_ids": entry_id_strs,
            "source_timeline_entries": [entry.model_dump_json() for entry in timeline_entries],
        }

        try:
            new_suggestion = ProjectSuggestion(
                id=uuid.uuid4(),
                suggested_name=name,
                embedding=embedding,
                confidence_score=confidence,
                rationale=rationale,
                status=SuggestionStatus.PENDING
            )
            self.session.add(new_suggestion)
            await self.session.flush()
            logger.info(f"Successfully created project suggestion '{name}' (confidence={confidence}).")
        except IntegrityError:
            await self.session.rollback()
            logger.warning(f"Race condition or duplicate detected for suggestion '{name}'.")

    async def _merge_suggestion_rationale(
        self,
        suggestion: ProjectSuggestion,
        new_timeline_entries: List[TimelineEntry],
        timeline_entry_ids: Optional[List[uuid.UUID]] = None,
    ):
        """Merges new timeline entries and entry UUIDs into an existing suggestion's rationale."""
        current_rationale = dict(suggestion.rationale) if isinstance(suggestion.rationale, dict) else {}

        source_entries = current_rationale.get("source_timeline_entries", [])
        if not isinstance(source_entries, list):
            source_entries = []
        else:
            source_entries = list(source_entries)

        new_entries_json = [entry.model_dump_json() for entry in new_timeline_entries]
        source_entries.extend(new_entries_json)
        current_rationale["source_timeline_entries"] = source_entries

        existing_entry_ids = current_rationale.get("timeline_entry_ids", [])
        if not isinstance(existing_entry_ids, list):
            existing_entry_ids = []
        else:
            existing_entry_ids = [str(eid) for eid in existing_entry_ids]

        for entry_id in timeline_entry_ids or []:
            entry_id_str = str(entry_id)
            if entry_id_str not in existing_entry_ids:
                existing_entry_ids.append(entry_id_str)
        current_rationale["timeline_entry_ids"] = existing_entry_ids

        entry_count, total_duration_s = _summarize_entries(source_entries)
        suggestion.confidence_score = compute_suggestion_confidence(entry_count, total_duration_s)  # type: ignore

        suggestion.rationale = current_rationale  # type: ignore
        flag_modified(suggestion, "rationale")

        try:
            await self.session.flush()
            logger.info(
                f"Successfully merged rationale for suggestion '{suggestion.suggested_name}' "
                f"(confidence={suggestion.confidence_score})."
            )
        except Exception as e:
            await self.session.rollback()
            logger.error(f"Failed to merge rationale for suggestion '{suggestion.suggested_name}': {e}")
