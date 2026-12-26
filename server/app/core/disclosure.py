"""Apply current disclosure policy to every ORM read made by an assistant tool.

Direct owner inspection/export is separate. This guard is activated only for
bounded assistant reads, including domain tools and SQL aggregates.
"""

from sqlalchemy import event, or_
from sqlalchemy.orm import ORMExecuteState, Session, with_loader_criteria


@event.listens_for(Session, "do_orm_execute")
def filter_assistant_reads(state: ORMExecuteState) -> None:
    scope = state.session.info.get("assistant_disclosure")
    if not scope or not state.is_select:
        return
    from app.services.context import disclosure_clause

    owner, area = scope[0], scope[1]
    # Whole-life assistant reads (owner chat, scope_all_areas grants)
    # include selected-area records; area-scoped reads never do.
    include_selected = bool(scope[2]) if len(scope) > 2 else False
    types = {
        "raw_logs": "raw_log",
        "source_records": "source_record",
        "source_connections": "source_connection",
        "entities": "entity",
        "relations": "relation",
        "measurements": "measurement",
        "events": "event",
        "captures": "capture",
        "file_attachments": "file_attachment",
        "content_chunks": "artifact_chunk",
        "evidence_documents": "evidence_document",
        "evidence_spans": "evidence_span",
        "memory_claims": "memory_claim",
        "memory_readings": "memory_reading",
        "memory_summaries": "memory_summary",
        "timeline_entries": "timeline",
        "daily_summaries": "daily_summary",
        "commitments": "commitment",
        "course_sections": "course_section",
        "class_meetings": "class_meeting",
        "learning_objectives": "learning_objective",
    }
    for mapper in state.all_mappers:
        model = mapper.class_
        kind = types.get(model.__tablename__)
        if model.__tablename__ == "search_documents":
            criterion = disclosure_clause(owner, model.source_type, model.source_id, area,
                                         include_selected_areas=include_selected)
        elif kind is not None:
            criterion = disclosure_clause(owner, kind, model.id, area,
                                         include_selected_areas=include_selected)
            for attribute, source_type in (
                ("source_event_id", "event"),
                ("source_file_id", "file_attachment"),
                ("source_chunk_id", "artifact_chunk"),
                ("capture_id", "capture"),
            ):
                column = getattr(model, attribute, None)
                if column is not None:
                    criterion = criterion & or_(column.is_(None), disclosure_clause(
                        owner, source_type, column, area,
                        include_selected_areas=include_selected))
        else:
            continue
        state.statement = state.statement.options(with_loader_criteria(model, criterion, include_aliases=True))
