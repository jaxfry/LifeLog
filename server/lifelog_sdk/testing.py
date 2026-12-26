import inspect
from collections.abc import Callable
from typing import Any

from lifelog_sdk.contracts import EventEnvelope, PollContext, PollPage


async def run_poller_contract(
    poll: Callable[[dict[str, Any]], Any],
    context: PollContext,
) -> PollPage:
    """Execute and validate an adapter exactly as the base runtime will."""
    raw = poll(context.model_dump())
    if inspect.isawaitable(raw):
        raw = await raw
    return PollPage.model_validate(raw)


def validate_normalizer(
    normalize: Callable[[dict[str, Any]], list[dict[str, Any]]],
    payload: dict[str, Any],
    *,
    require_provenance: bool = False,
) -> list[EventEnvelope]:
    """Validate normalizer output; connector normalizers must pass provenance."""
    events = normalize(payload)
    if require_provenance:
        from lifelog_sdk.provenance import validate_connector_event

        for event in events:
            validate_connector_event(event)
    return [EventEnvelope.model_validate(item) for item in events]


def assert_no_secret_echo(page: PollPage, context: PollContext) -> None:
    serialized = page.model_dump_json()
    leaked = [key for key, value in context.secrets.items() if value and value in serialized]
    if leaked:
        raise AssertionError(f"Poll result leaked secret values for keys: {', '.join(leaked)}")
