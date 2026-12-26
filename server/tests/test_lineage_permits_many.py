"""Bulk lineage verdicts must equal per-target lineage_permits (impl-x perf).

The drain was quadratic because _known_context walked every candidate
reading's full upstream closure (known-context edges make that ~all of
history) per scope job. lineage_permits_many walks descendants of blocking
seeds instead; these tests pin exact equivalence across restriction shapes
so the speedup cannot weaken privacy semantics.
"""
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.captures import Capture
from app.models.ingest import Event, RawLog
from app.services.context import lineage_permits, lineage_permits_many, set_policy
from app.services.memory_dependencies import depend

NOW = datetime.now(UTC).replace(tzinfo=None)
AREA_A, AREA_B, AREA_C = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


async def _assert_equivalent(session, owner, targets):
    for areas in ([None], [AREA_A], [AREA_B], [AREA_A, AREA_B], [AREA_C], []):
        for processing in (False, True):
            for include_selected in (False, True):
                bulk = await lineage_permits_many(
                    session, owner, targets, areas=areas,
                    processing=processing,
                    include_selected_areas=include_selected,
                )
                for kind, identifier in targets:
                    expected = any([
                        await lineage_permits(
                            session, owner, kind, identifier, area,
                            processing=processing,
                            include_selected_areas=include_selected,
                        )
                        for area in areas
                    ])
                    assert bulk[(kind, identifier)] == expected, (
                        kind, areas, processing, include_selected,
                    )


@pytest.mark.asyncio
async def test_bulk_lineage_matches_per_target(session: AsyncSession) -> None:
    owner, other = uuid.uuid4(), uuid.uuid4()
    session.add_all([
        User(id=owner, username=f"owner-{owner.hex[:8]}", hashed_password="x"),
        User(id=other, username=f"other-{other.hex[:8]}", hashed_password="x"),
    ])
    captures = {}
    for name, user_id, privacy, status in (
        ("plain", owner, {}, "ready"),
        ("private_privacy", owner, {"visibility": "private"}, "ready"),
        ("excluded", owner, {"excluded": True}, "ready"),
        ("excluded_truthy", owner, {"excluded": "yes"}, "ready"),
        ("no_process", owner, {"process": False}, "ready"),
        ("cancelled", owner, {}, "cancelled"),
        ("other_owner", other, {}, "ready"),
        ("selected_src", owner, {}, "ready"),
        ("selected_src_b", owner, {}, "ready"),
    ):
        capture = Capture(user_id=user_id, kind="note", captured_at=NOW,
                          privacy=privacy, status=status)
        session.add(capture)
        captures[name] = capture
    log = RawLog(owner_user_id=owner, device_id="d", extension_id="e", payload_hash="x")
    session.add(log)
    await session.flush()
    events = {}
    for name, superseded in (("live", False), ("superseded", True)):
        event = Event(owner_user_id=owner, source_log_id=log.id,
                      event_type="note", start_time=NOW, is_superseded=superseded)
        session.add(event)
        events[name] = event
    await session.flush()

    readings = {name: uuid.uuid4() for name in (
        "plain", "private_privacy", "excluded", "excluded_truthy", "no_process",
        "cancelled", "other_owner", "missing_capture", "live_event",
        "superseded_event", "selected", "selected_intersection", "cycle_a",
        "cycle_b", "deep",
    )}
    for name in ("plain", "private_privacy", "excluded", "excluded_truthy",
                 "no_process", "cancelled", "other_owner"):
        await depend(session, owner, "capture", captures[name].id,
                     "memory_reading", readings[name])
    await depend(session, owner, "capture", uuid.uuid4(),  # erased capture
                 "memory_reading", readings["missing_capture"])
    await depend(session, owner, "event", events["live"].id,
                 "memory_reading", readings["live_event"])
    await depend(session, owner, "event", events["superseded"].id,
                 "memory_reading", readings["superseded_event"])
    await depend(session, owner, "capture", captures["selected_src"].id,
                 "memory_reading", readings["selected"])
    # Two selected ancestors allowing disjoint areas: no area permits.
    await depend(session, owner, "capture", captures["selected_src"].id,
                 "memory_reading", readings["selected_intersection"])
    await depend(session, owner, "capture", captures["selected_src_b"].id,
                 "memory_reading", readings["selected_intersection"])
    # Cycle with a plain capture feeding it.
    await depend(session, owner, "capture", captures["plain"].id,
                 "memory_reading", readings["cycle_a"])
    await depend(session, owner, "memory_reading", readings["cycle_a"],
                 "memory_reading", readings["cycle_b"])
    await depend(session, owner, "memory_reading", readings["cycle_b"],
                 "memory_reading", readings["cycle_a"])
    # Deep chain off the plain reading.
    await depend(session, owner, "memory_reading", readings["plain"],
                 "memory_reading", readings["deep"])
    await session.flush()

    await set_policy(session, owner, "capture", captures["selected_src"].id,
                     visibility="selected_areas", allowed_area_ids=[AREA_A])
    await set_policy(session, owner, "capture", captures["selected_src_b"].id,
                     visibility="selected_areas", allowed_area_ids=[AREA_B])
    await session.flush()

    targets = [("memory_reading", identifier) for identifier in readings.values()]
    targets += [("capture", captures["plain"].id),
                ("capture", captures["private_privacy"].id),
                ("capture", uuid.uuid4()),
                ("event", events["superseded"].id),
                ("event", events["live"].id)]
    await _assert_equivalent(session, owner, targets)

    # Private policy deep upstream blocks descendants in every mode.
    await set_policy(session, owner, "capture", captures["plain"].id,
                     visibility="private")
    await session.flush()
    await _assert_equivalent(session, owner, targets)

    # Excluded sensitivity on a mid-chain reading; global policy elsewhere.
    await set_policy(session, owner, "memory_reading", readings["plain"],
                     visibility="global", sensitivity="excluded")
    await set_policy(session, owner, "capture", captures["selected_src"].id,
                     visibility="global")
    await session.flush()
    await _assert_equivalent(session, owner, targets)


@pytest.mark.asyncio
async def test_bulk_lineage_empty_targets(session: AsyncSession) -> None:
    assert await lineage_permits_many(session, uuid.uuid4(), [], areas=[None]) == {}
