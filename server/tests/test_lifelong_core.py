import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.models.school import AcademicWork  # noqa: F401  (registers school tables for test DB cleanup)


@pytest.mark.integration
def test_core_runs_with_school_package_and_tables_unavailable(tmp_path: Path) -> None:
    server = Path(__file__).parents[1]
    url = f"sqlite+aiosqlite:///{tmp_path / 'core_only_test.db'}"
    environment = {**os.environ, "DATABASE_URL": url, "TEST_DATABASE_URL": url,
                   "SCHOOL_ENABLED": "false", "DEBUG": "true", "PYTHONPATH": str(server),
                   "SECRET_KEY": "isolated-domain-probe-fixture-only"}
    # uv is the documented runner, but not every environment has it
    # (megaloop VM); the probe only needs an interpreter with the
    # server deps, which the test process itself is running under.
    probe = str(server / "tests/probes/core_without_school.py")
    command = (["uv", "run", "--no-sync", "python", probe]
               if shutil.which("uv") else [sys.executable, probe])
    result = subprocess.run(
        command,
        cwd=server, env=environment, capture_output=True, text=True,
        # Import-heavy fresh process; 45s flaked under swarm load
        # (integration-12: probe passes direct, 156s wall contended).
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS: School absent" in result.stdout


@pytest.mark.unit
def test_disabling_school_removes_domain_tools_and_hooks() -> None:
    from app.composition import configure_life_areas
    from app.core.config import settings
    from app.services import capture_hooks, planning_inputs, tools

    original = settings.SCHOOL_ENABLED
    try:
        settings.SCHOOL_ENABLED = True
        configure_life_areas()


        assert "school_today" in tools.tool_catalog()
        assert capture_hooks.observers
        assert planning_inputs.contributors

        settings.SCHOOL_ENABLED = False
        configure_life_areas()
        assert "school_today" not in tools.tool_catalog()
        assert "current_workload" in tools.tool_catalog()
        assert not capture_hooks.observers
        assert not planning_inputs.contributors
    finally:
        settings.SCHOOL_ENABLED = original
        configure_life_areas()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_arq_startup_composes_enabled_life_areas(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from app.workers.main import WorkerSettings

    configure = Mock()
    monkeypatch.setattr("app.composition.configure_life_areas", configure)
    await WorkerSettings.on_startup({})
    configure.assert_called_once_with()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_disabled_school_tools_are_not_offered_to_model(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic_ai.tools import ToolDefinition

    from app.core.config import settings
    from app.services.school_intelligence import _prepare_school_tool

    tool = ToolDefinition(name="get_school_today")
    monkeypatch.setattr(settings, "SCHOOL_ENABLED", False)
    assert await _prepare_school_tool(None, tool) is None
    monkeypatch.setattr(settings, "SCHOOL_ENABLED", True)
    assert await _prepare_school_tool(None, tool) is tool
