"""Migration chain integrity (DN consolidation).

Replaces five per-integration exact-head pins (integration4/5/6/8/16)
that had to be rewritten by every lane adding a migration — the pin
defended the renumbering history, not a user promise. The promise is
only: one head, one linear chain, every revision on it exactly once.
"""
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory


@pytest.mark.unit
def test_migration_chain_single_linear_head():
    server = Path(__file__).resolve().parents[1]
    config = Config(str(server / "alembic.ini"))
    config.set_main_option("script_location", str(server / "alembic"))
    script = ScriptDirectory.from_config(config)
    heads = script.get_heads()
    assert len(heads) == 1, f"expected single migration head, got {heads}"
    seen = []
    revision = script.get_revision(heads[0])
    while revision is not None:
        assert revision.revision not in seen, f"cycle at {revision.revision}"
        seen.append(revision.revision)
        down = revision.down_revision
        assert down is None or isinstance(down, str), (
            f"branch/merge revision {revision.revision}: down={down!r}")
        revision = script.get_revision(down) if down else None
    all_revisions = {r.revision for r in script.walk_revisions()}
    assert set(seen) == all_revisions, (
        f"revisions off the head chain: {all_revisions - set(seen)}")
