from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime, BaseModel, ConfigDict, Field, StrictInt,
    StringConstraints, field_validator, model_validator,
)

Label = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]{0,62}$")]
Money = Annotated[StrictInt, Field(ge=0, le=10**18)]
Count = Annotated[StrictInt, Field(ge=0, le=10**9)]
Revision = Annotated[StrictInt, Field(gt=0, le=2_000_000_000)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Event(Model):
    event_id: Label
    occurred_at: AwareDatetime

    @field_validator("occurred_at", mode="before")
    @classmethod
    def timestamp(cls, value):
        if not isinstance(value, str) or "T" not in value:
            raise ValueError("RFC3339 timestamp required")
        return value

    @field_validator("occurred_at")
    @classmethod
    def utc(cls, value):
        try:
            return value.astimezone(timezone.utc)
        except OverflowError:
            raise ValueError("Timestamp out of range") from None


class Usage(Event):
    kind: Literal["usage"]
    model: Label
    input_tokens: Count
    output_tokens: Count


class Allocation(Model):
    cluster: Label
    namespace: Label
    workload: Label
    nano_usd: Money


class AllocationSnapshot(Event):
    kind: Literal["allocation"]
    revision: Revision
    items: list[Allocation] = Field(max_length=250)

    @field_validator("items")
    @classmethod
    def normalize(cls, items):
        by_key = {(x.cluster, x.namespace, x.workload): x for x in items}
        if len(items) != len(by_key):
            raise ValueError("Duplicate workload")
        return [by_key[key] for key in sorted(by_key)]


class Invoice(Event):
    kind: Literal["invoice"]
    revision: Revision
    nano_usd: Money


Fact = Annotated[Usage | AllocationSnapshot | Invoice, Field(discriminator="kind")]


class Tenant(Model):
    name: Label
    daily_budget: Annotated[StrictInt, Field(gt=0, le=10**18)]
    tolerance: Money
    keys: dict[Annotated[str, StringConstraints(pattern="^[0-9a-f]{64}$")],
               Literal["meter", "finance", "reader"]] = Field(min_length=1)


class Configuration(Model):
    tenants: list[Tenant] = Field(min_length=1)

    @model_validator(mode="after")
    def unique(self):
        names = [t.name for t in self.tenants]
        keys = [k for t in self.tenants for k in t.keys]
        if len(set(names)) != len(names) or len(set(keys)) != len(keys):
            raise ValueError("Duplicate tenant or key")
        return self


class Rejected(Exception):
    def __init__(self, code: str, status: int = 409):
        self.code, self.status = code, status
        super().__init__(code)


def validate_window(event: Event, now: datetime) -> date:
    when = event.occurred_at
    if when > now + timedelta(minutes=5) or when.date() > now.date():
        raise Rejected("future", 422)
    if (now.date() - when.date()).days > 90:
        raise Rejected("outside_window", 422)
    return when.date()


def signals(total: int, budget: int, variance: int | None, tolerance: int) -> tuple[str, str]:
    usage = "over" if total >= budget else "warning" if total * 5 >= budget * 4 else "normal"
    if variance is None:
        return usage, "pending"
    return usage, "drift" if abs(variance) > tolerance else "matched"
