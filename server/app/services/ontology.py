from collections import Counter
from dataclasses import dataclass, field

# Silent flattening is how structure died in ontology v1: unknown types /
# predicates degrade to concept/relates_to but are now counted, observably.
UNKNOWN_TYPE_COUNTS: Counter = Counter()
UNKNOWN_PREDICATE_COUNTS: Counter = Counter()

CORE_ONTOLOGY_VERSION = "2"


@dataclass(frozen=True)
class PredicateDefinition:
    name: str
    subject_types: frozenset[str] = field(default_factory=lambda: frozenset({"entity"}))
    object_types: frozenset[str] = field(default_factory=lambda: frozenset({"entity"}))
    aliases: frozenset[str] = field(default_factory=frozenset)


class OntologyRegistry:
    """Small, versioned vocabulary gate for canonical memory projections."""

    def __init__(self) -> None:
        self.version = CORE_ONTOLOGY_VERSION
        # Additive only: canonical types are a query vocabulary, never a
        # ceiling on a life (audit E1). Unknown types coerce to
        # "concept" for querying but the raw type is preserved by
        # callers (see normalize_*_detailed) — pet/medication/vehicle/
        # subscription/routine were the audit's missing-life examples.
        self.entity_types = {
            "activity",
            "application",
            "assignment",
            "commitment",
            "concept",
            "course",
            "document",
            "domain",
            "event",
            "media",
            "medication",
            "organization",
            "person",
            "person_circle",  # DO: grouping, not a merged person
            "pet",
            "place",
            "household",
            "project",
            "routine",
            "subscription",
            "topic",
            "vehicle",
        }
        definitions = [
            PredicateDefinition("assigned_by"),
            PredicateDefinition("belongs_to"),
            PredicateDefinition("browsed", subject_types=frozenset({"event"})),
            PredicateDefinition("completed"),
            PredicateDefinition("depends_on"),
            PredicateDefinition("derived_from"),
            PredicateDefinition("discussed"),
            PredicateDefinition("concerns", subject_types=frozenset({"event"})),
            PredicateDefinition(
                "for_course",
                subject_types=frozenset({"entity", "event"}),
            ),
            PredicateDefinition("has_topic"),
            PredicateDefinition("inferred_from"),
            PredicateDefinition("is_assignment", subject_types=frozenset({"event"})),
            PredicateDefinition("located_at"),
            PredicateDefinition("mentioned_in"),
            PredicateDefinition("relates_to", aliases=frozenset({"related_to"})),
            PredicateDefinition("scheduled_for"),
            PredicateDefinition("used_app", subject_types=frozenset({"event"})),
            # Ontology v2 (additive): structure predicates. Without these,
            # inferred job/school/routine structure flattened to relates_to.
            PredicateDefinition("works_at"),
            PredicateDefinition("attends"),
            PredicateDefinition("enrolled_in"),
            PredicateDefinition("member_of"),
            PredicateDefinition("has_routine"),
            PredicateDefinition("participates_in"),
            PredicateDefinition("lives_at"),
            PredicateDefinition("client_of"),
            PredicateDefinition("teaches"),
            PredicateDefinition("cares_for"),
        ]
        self.predicates = {definition.name: definition for definition in definitions}
        self.predicate_aliases = {
            alias: definition.name
            for definition in definitions
            for alias in definition.aliases
        }

    def with_manifest(self, manifest: object) -> "OntologyRegistry":
        """Return a bounded registry with manifest-declared compatible additions."""
        registry = OntologyRegistry()
        for definition in getattr(manifest, "ontology_entity_types", []):
            registry.entity_types.add(definition.name)
        for definition in getattr(manifest, "ontology_predicates", []):
            existing = registry.predicates.get(definition.name)
            candidate = PredicateDefinition(
                definition.name,
                subject_types=frozenset(definition.subject_types),
                object_types=frozenset(definition.object_types),
                aliases=frozenset(definition.aliases),
            )
            if existing is not None and existing != candidate:
                raise ValueError(
                    f"ontology predicate {definition.name!r} conflicts with the core definition"
                )
            registry.predicates[definition.name] = candidate
            for alias in definition.aliases:
                prior = registry.predicate_aliases.get(alias)
                if prior is not None and prior != definition.name:
                    raise ValueError(f"ontology alias {alias!r} is already assigned")
                registry.predicate_aliases[alias] = definition.name
        return registry

    def normalize_entity_type(self, value: str) -> tuple[str, bool]:
        normalized = _snake_case(value)
        if normalized in self.entity_types:
            return normalized, True
        UNKNOWN_TYPE_COUNTS[normalized] += 1
        return "concept", False

    def normalize_predicate(self, value: str) -> tuple[str, bool]:
        normalized = _snake_case(value)
        canonical = self.predicate_aliases.get(normalized, normalized)
        if canonical in self.predicates:
            return canonical, True
        UNKNOWN_PREDICATE_COUNTS[normalized] += 1
        return "relates_to", False

    def normalize_entity_type_detailed(self, value: str) -> dict:
        """Canonical type for querying + the raw claim, preserved.

        Silent coercion (unknown -> "concept") destroyed the model's
        actual claim; callers store this dict so the raw type survives
        alongside the canonical one and a future ontology version can
        re-map without re-extraction.
        """
        canonical, known = self.normalize_entity_type(value)
        return {"canonical": canonical, "raw": value, "known": known}

    def normalize_predicate_detailed(self, value: str) -> dict:
        canonical, known = self.normalize_predicate(value)
        return {"canonical": canonical, "raw": value, "known": known}

    def validate_relation(
        self,
        predicate: str,
        *,
        subject_kind: str = "entity",
        object_kind: str = "entity",
    ) -> bool:
        definition = self.predicates.get(predicate)
        return bool(
            definition
            and subject_kind in definition.subject_types
            and object_kind in definition.object_types
        )


def _snake_case(value: str) -> str:
    result = []
    previous_separator = True
    for character in value.casefold().strip():
        if character.isalnum():
            result.append(character)
            previous_separator = False
        elif not previous_separator:
            result.append("_")
            previous_separator = True
    return "".join(result).strip("_")


ontology_registry = OntologyRegistry()
