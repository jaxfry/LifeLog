from datetime import datetime

from pydantic import BaseModel, Field, model_validator


class AcademicWorkCandidate(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    kind: str = Field(
        default="assignment",
        pattern=r"^(assignment|test|quiz|project|reading|practice|other)$",
    )
    description: str | None = None
    due_at: datetime | None = None
    not_before: datetime | None = None
    original_due_phrase: str | None = None
    date_precision: str | None = Field(
        default=None,
        pattern=r"^(exact|date|week|relative|unknown)$",
    )
    timezone_assumption: str | None = None
    estimate_min_minutes: int | None = Field(default=None, ge=0, le=10_000)
    estimate_max_minutes: int | None = Field(default=None, ge=0, le=10_000)
    evidence_quote: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def validate_estimate(self) -> "AcademicWorkCandidate":
        if (
            self.estimate_min_minutes is not None
            and self.estimate_max_minutes is not None
            and self.estimate_max_minutes < self.estimate_min_minutes
        ):
            raise ValueError("estimate maximum cannot be below minimum")
        return self


class LearningObjectiveCandidate(BaseModel):
    description: str = Field(min_length=1, max_length=1000)
    evidence_quote: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(ge=0, le=1)


class AcademicExtraction(BaseModel):
    schoolwork: list[AcademicWorkCandidate] = Field(default_factory=list)
    learning_objectives: list[LearningObjectiveCandidate] = Field(default_factory=list)
