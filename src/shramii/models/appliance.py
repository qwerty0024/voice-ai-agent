"""Pydantic models for home appliance details extracted from customer conversations."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class ApplianceType(str, Enum):
    """Supported home appliance categories."""

    AC = "AC"
    REFRIGERATOR = "Refrigerator"
    WASHING_MACHINE = "Washing Machine"
    MICROWAVE = "Microwave"
    WATER_PURIFIER = "Water Purifier"
    GEYSER = "Geyser"
    OTHER = "Other"


class IssueSeverity(str, Enum):
    """Urgency/severity of the reported appliance problem."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ApplianceDetails(BaseModel):
    """Structured appliance information used for technician skill matching."""

    appliance_type: ApplianceType = Field(..., description="Primary appliance category.")
    brand: str | None = Field(default=None, description="Appliance brand if mentioned.")
    model_number: str | None = Field(default=None, description="Model identifier if provided.")
    issue_description: str = Field(
        ...,
        min_length=3,
        description="Concise normalized English summary of the appliance issue.",
    )
    severity: IssueSeverity = Field(
        default=IssueSeverity.MEDIUM,
        description="Estimated operational severity (critical triggers immediate review).",
    )
    error_code: str | None = Field(
        default=None,
        description="Displayed appliance error code, if mentioned by the customer.",
    )
    under_warranty: bool | None = Field(
        default=None,
        description="Whether the customer reported the appliance as under warranty.",
    )
    symptoms: list[str] = Field(
        default_factory=list,
        description="Normalized list of observed symptoms (e.g., 'not cooling', 'water leak').",
    )
