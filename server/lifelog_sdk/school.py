"""Versioned School observation contracts shared by adapters and LifeLog."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SchoolObservation(BaseModel):
    """One typed source observation; omitted fields stay distinguishable from null."""

    model_config = ConfigDict(extra="forbid")

    contract: str
    external_key: str = Field(min_length=1, max_length=500)
    external_revision: str | None = Field(default=None, max_length=500)
    source_updated_at: datetime | None = None
    occurred_at: datetime | None = None
    deleted: bool = False
    data: dict[str, Any] = Field(default_factory=dict)
    present_fields: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_present_fields(self) -> "SchoolObservation":
        self.present_fields = sorted(set(self.present_fields))
        unknown = set(self.present_fields) - set(self.data)
        if unknown:
            raise ValueError(f"present_fields missing from data: {sorted(unknown)}")
        return self


class CourseSectionObservation(SchoolObservation):
    contract: Literal["school.course_section.observed.v1"] = "school.course_section.observed.v1"


class MeetingObservation(SchoolObservation):
    contract: Literal["school.meeting.observed.v1"] = "school.meeting.observed.v1"


class AcademicWorkObservation(SchoolObservation):
    contract: Literal["school.work.observed.v1"] = "school.work.observed.v1"


class SubmissionObservation(SchoolObservation):
    contract: Literal["school.submission.observed.v1"] = "school.submission.observed.v1"


class ResultObservation(SchoolObservation):
    contract: Literal["school.result.observed.v1"] = "school.result.observed.v1"


class MaterialObservation(SchoolObservation):
    contract: Literal["school.material.observed.v1"] = "school.material.observed.v1"


SCHOOL_OBSERVATION_TYPES = {
    "school.course_section.observed.v1": CourseSectionObservation,
    "school.meeting.observed.v1": MeetingObservation,
    "school.work.observed.v1": AcademicWorkObservation,
    "school.submission.observed.v1": SubmissionObservation,
    "school.result.observed.v1": ResultObservation,
    "school.material.observed.v1": MaterialObservation,
}


def validate_school_observation(value: dict[str, Any]) -> SchoolObservation:
    contract = value.get("contract")
    model = SCHOOL_OBSERVATION_TYPES.get(str(contract))
    if model is None:
        raise ValueError(f"Unsupported School observation contract: {contract!r}")
    return model.model_validate(value)
