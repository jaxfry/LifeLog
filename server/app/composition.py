"""Application composition for the optional first-party School module."""

from app.core.config import school_module_composed
from app.services import capture_hooks, planning_inputs


def configure_life_areas() -> None:
    """Compose optional domains without changing the base runtime.

    Disabling School restores the exact base capture, planning and tool surface.
    Historical rows are never deleted by composition.
    """
    from app.services import tools

    capture_hooks.observers = ()
    planning_inputs.contributors = ()
    tools._HANDLERS.clear()
    tools._HANDLERS.update(tools.BASE_HANDLERS)
    if school_module_composed():
        from app.services.intelligence import assistant_agent
        from app.services.school_intelligence import register_tools
        from app.services.school_support import SchoolCaptureObserver, school_planning_inputs
        from app.services.school_tools import HANDLERS

        capture_hooks.observers = (SchoolCaptureObserver(),)
        planning_inputs.contributors = (school_planning_inputs,)
        tools._HANDLERS.update(HANDLERS)
        register_tools(assistant_agent)
