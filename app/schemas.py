
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


_Date = date


class MaintenanceIn(BaseModel):

    serial: str = Field(min_length=1)
    dc: str | None = None
    type: str = Field(min_length=1)
    date: date


VOID_REASONS = [
    "Entered by mistake",
    "Wrong drive",
    "Wrong date or type",
    "Duplicate of another record",
    "Other"
]


class MaintenanceVoidIn(BaseModel):

    reason: str = Field(min_length=1)
    note: str | None = Field(
        default=None,
        max_length=150
    )


class MaintenanceEditIn(BaseModel):

    type: str | None = Field(
        default=None,
        min_length=1
    )

    date: _Date | None = None


class ReplacementIn(BaseModel):

    oldSerial: str = Field(min_length=1)

    newSerial: str = Field(min_length=1)

    date: date

    reason: str = Field(min_length=1)


class DataCenterIn(BaseModel):

    name: str = Field(
        min_length=1,
        max_length=50
    )

    location: str = Field(
        min_length=1,
        max_length=100
    )


class DriveIn(BaseModel):

    serial: str = Field(
        min_length=1,
        max_length=50
    )

    model: str = Field(
        min_length=1,
        max_length=50
    )

    capacityTb: int = Field(gt=0)

    dc: str = Field(min_length=1)

    status: str = "Healthy"

    deploymentStatus: Literal[
        "installed",
        "spare",
        "reserved"
    ] = "installed"


class ReadingIn(BaseModel):

    temperature: float = Field(ge=-40, le=150, allow_inf_nan=False)

    powerOnHours: int = Field(ge=0, le=2147483647)

    reallocatedSectors: int = Field(0, ge=0, le=2147483647)

    spinRetryCount: int = Field(0, ge=0, le=2147483647)

    endToEndError: int = Field(0, ge=0, le=2147483647)

    reportedUncorrectable: int = Field(0, ge=0, le=2147483647)

    commandTimeout: int = Field(0, ge=0, le=2147483647)

    currentPendingSector: int = Field(0, ge=0, le=2147483647)

    offlineUncorrectable: int = Field(0, ge=0, le=2147483647)


class DriveUpdate(BaseModel):

    serial: str = Field(
        min_length=1,
        max_length=50
    )

    model: str = Field(
        min_length=1,
        max_length=50
    )

    capacityTb: int = Field(gt=0)

    dc: str = Field(min_length=1)

    status: str = Field(min_length=1)


class AssistantIn(BaseModel):

    predictionId: int | None = Field(default=None, gt=0)

    riskLevel: str | None = None

    failureProbability: float | None = Field(
        default=None,
        ge=0,
        le=1
    )


class DeploymentIn(BaseModel):

    deploymentStatus: Literal[
        "installed",
        "spare",
        "reserved"
    ]
