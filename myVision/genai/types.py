"""Structured output types for GenAI fast behavior triage."""

from pydantic import BaseModel, ConfigDict, Field, model_validator


class FastBehaviorFinding(BaseModel):
    """A dangerous behavior or phenomenon reported by fast triage."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    title: str = Field(
        min_length=1,
        max_length=80,
        description="Clear, direct name of the visible behavior or phenomenon.",
    )
    confidence: float = Field(
        ge=0.5,
        le=1.0,
        description="Confidence that the behavior or phenomenon is visible.",
    )
    evidence: str = Field(
        min_length=1,
        max_length=160,
        description="Short visible evidence for the finding.",
    )


class FastTriageOutput(BaseModel):
    """Dangerous behaviors or phenomena found in a preview sequence."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    title: str = Field(
        min_length=1,
        max_length=80,
        description="Clear, direct overall title for the most important finding.",
    )
    behaviors: list[FastBehaviorFinding] = Field(
        default_factory=list,
        max_length=8,
        description=(
            "Dangerous behaviors or phenomena visible in the frames, ordered "
            "from most to least important. Empty when only normal activity is visible."
        ),
    )
    summary: str = Field(
        min_length=1,
        max_length=200,
        description="One short sentence summarizing the result.",
    )
    score: float = Field(
        ge=0.0,
        le=1.0,
        description=(
            "Overall confidence or urgency of the result as a decimal between "
            "0.0 and 1.0. Use 0 when no dangerous behavior or phenomenon is visible."
        ),
    )
    risk_level: int = Field(
        ge=0,
        le=2,
        description=(
            "Risk level for the review: 0 = normal, 1 = needs review, "
            "2 = security concern."
        ),
    )

    @model_validator(mode="after")
    def validate_score_and_risk_level(self) -> "FastTriageOutput":
        """Keep the overall score and risk level consistent with the findings."""
        if not self.behaviors:
            if self.score != 0 or self.risk_level != 0:
                raise ValueError(
                    "score and risk_level must be 0 when no behaviors are reported"
                )
        elif self.risk_level == 0:
            raise ValueError("risk_level must be 1 or 2 when behaviors are reported")

        return self
