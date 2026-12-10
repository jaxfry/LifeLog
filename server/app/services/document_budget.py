"""Input-dependent document budgets within explicit deployment ceilings."""

import math
from dataclasses import asdict, dataclass

from app.core.config import settings
from app.services.ai import count_tokens


class DocumentCapacityError(ValueError):
    """The whole document cannot fit the configured deployment policy."""


def estimate_text_tokens(text: str) -> int:
    # A conservative planning estimate, not measured provider usage. Include
    # non-English and structured input; never treat character count as tokens.
    return math.ceil(max(count_tokens(text), len(text.encode("utf-8")) / 3) * 1.2)


@dataclass(frozen=True)
class DocumentBudget:
    pages: int
    estimated_input_tokens: int
    max_output_tokens: int
    max_total_tokens: int
    timeout_seconds: float
    cost_usd: float
    reasoning_effort: str

    def snapshot(self) -> dict:
        return {**asdict(self), "input_estimate_basis": "conservative_text_and_image_allowance",
                "context_ceiling_tokens": settings.DOCUMENT_CONTEXT_TOKENS}


def document_budget(
    text: str, *, pages: int, image_pages: int = 0, tool_schema_allowance: int = 0,
) -> DocumentBudget:
    pages = max(1, pages)
    if pages > settings.DOCUMENT_MAX_PAGES:
        raise DocumentCapacityError(f"Document has {pages} pages; configured limit is {settings.DOCUMENT_MAX_PAGES}")
    # Image tokenization is provider-specific. This is an explicit conservative
    # allowance for 2x PDF renders/2048px images, not a claim of measured tokens.
    estimated_input = estimate_text_tokens(text) + image_pages * 4096 + tool_schema_allowance
    output = min(settings.DOCUMENT_MAX_OUTPUT_TOKENS,
                 max(8192, pages * 1536 + estimated_input // 2))
    # Leave space for tool results and one repair/final turn in the context.
    if estimated_input + output + 8192 > settings.DOCUMENT_CONTEXT_TOKENS:
        raise DocumentCapacityError("Complete document exceeds the configured model context; no pages were interpreted")
    total = max(32768, 3 * (estimated_input + output + 4096))
    if total > settings.DOCUMENT_MAX_RUN_TOKENS:
        raise DocumentCapacityError(
            "Complete document exceeds the configured run token ceiling; no pages were interpreted"
        )
    scale = max(1.0, pages / 4, estimated_input / 6000)
    return DocumentBudget(pages, estimated_input, output, total,
                          min(settings.DOCUMENT_RUN_TIMEOUT_SECONDS, max(180, 60 + pages * 12 + output / 128)),
                          min(settings.DOCUMENT_MAX_COST_USD, settings.INTELLIGENCE_RUN_COST_USD * scale),
                          settings.DOCUMENT_REASONING_EFFORT)
