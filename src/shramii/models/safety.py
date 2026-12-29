"""Pydantic model for safety hazard detection flags."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field, model_validator


class SafetyFlagType(str, Enum):
    """Safety hazard categories requiring deterministic escalation or immediate guidance."""

    ELECTRICAL_SPARK = "electrical_spark"
    SMOKE_OR_FIRE = "smoke_or_fire"
    BURNING_SMELL = "burning_smell"
    GAS_LEAK = "gas_leak"
    WATER_NEAR_WIRING = "water_near_wiring"
    ELECTRIC_SHOCK = "electric_shock"
    SHORT_CIRCUIT = "short_circuit"
    OTHER_HAZARD = "other_hazard"


class SafetySeverity(str, Enum):
    """Risk severity level for detected safety hazards."""

    NONE = "none"
    WARNING = "warning"
    CRITICAL = "critical"


class SafetyFlags(BaseModel):
    """Structured safety flags extracted from customer speech/text."""

    has_safety_risk: bool = Field(
        default=False,
        description="True when any potentially dangerous appliance hazard is detected.",
    )
    flags: list[SafetyFlagType] = Field(
        default_factory=list,
        description="Specific hazard categories identified.",
    )
    severity: SafetySeverity = Field(
        default=SafetySeverity.NONE,
        description="Highest severity across all detected hazards.",
    )
    evidence_snippets: list[str] = Field(
        default_factory=list,
        description="Exact phrases from the customer transcript that triggered the flag.",
    )
    immediate_action_required: bool = Field(
        default=False,
        description="True when customer should be advised to turn off power/gas and escalate immediately.",
    )

    @model_validator(mode="after")
    def sync_risk_flags(self) -> SafetyFlags:
        """Keep `has_safety_risk`, `severity`, and `immediate_action_required` consistent."""
        if self.flags:
            self.has_safety_risk = True
            if self.severity == SafetySeverity.NONE:
                self.severity = SafetySeverity.WARNING
        if self.severity == SafetySeverity.CRITICAL:
            self.has_safety_risk = True
            self.immediate_action_required = True
        return self
