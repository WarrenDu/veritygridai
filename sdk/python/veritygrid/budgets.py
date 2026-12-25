"""Read-only refund budget snapshots returned by the gateway."""

import re
from dataclasses import dataclass, fields
from datetime import datetime, timedelta, timezone
from decimal import Context, Decimal, DecimalException, localcontext
from typing import Any, Literal


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or "T" not in value:
        raise ValueError
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError
    return parsed.astimezone(timezone.utc)


def _amount(value: Any) -> Decimal:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?", value):
        raise ValueError
    number = Decimal(value)
    _, digits, exponent = number.as_tuple()
    if exponent < -2 and any(digits[exponent + 2:]):
        raise ValueError
    return number


@dataclass(frozen=True)
class RefundBudgetPeriod:
    spent: Decimal
    reserved: Decimal
    limit: Decimal | None
    remaining: Decimal | None
    resets_at: datetime

    @classmethod
    def _parse(cls, data: Any, reset: datetime) -> "RefundBudgetPeriod":
        if not isinstance(data, dict) or data.keys() != {field.name for field in fields(cls)}:
            raise ValueError
        if _timestamp(data["resets_at"]) != reset:
            raise ValueError
        spent, reserved = _amount(data["spent"]), _amount(data["reserved"])
        if data["limit"] is None and data["remaining"] is None:
            return cls(spent, reserved, None, None, reset)
        limit, remaining = _amount(data["limit"]), _amount(data["remaining"])
        # Match the gateway's default decimal arithmetic independently of caller precision.
        with localcontext(Context(prec=28)):
            if not limit or remaining != max(0, limit - spent - reserved):
                raise ValueError
        return cls(spent, reserved, limit, remaining, reset)


def _periods(data: dict) -> tuple[datetime, RefundBudgetPeriod, RefundBudgetPeriod]:
    as_of = _timestamp(data["as_of"])
    today = as_of.replace(hour=0, minute=0, second=0, microsecond=0)
    next_month = (today.replace(day=1) + timedelta(days=31)).replace(day=1)
    try:
        daily = RefundBudgetPeriod._parse(data["daily"], today + timedelta(days=1))
        monthly = RefundBudgetPeriod._parse(data["monthly"], next_month)
    except DecimalException:
        raise ValueError from None
    if daily.spent > monthly.spent or daily.reserved > monthly.reserved:
        raise ValueError
    return as_of, daily, monthly


@dataclass(frozen=True)
class AgentRefundBudget:
    as_of: datetime
    daily: RefundBudgetPeriod
    monthly: RefundBudgetPeriod
    policy_status: Literal["ACTIVE", "NO_POLICY", "MULTIPLE_POLICIES", "INVALID_POLICY"]
    policy_version: str | None

    @classmethod
    def _parse(cls, data: Any) -> "AgentRefundBudget":
        if not isinstance(data, dict) or data.keys() != {field.name for field in fields(cls)}:
            raise ValueError
        status, version = data["policy_status"], data["policy_version"]
        if status in ("ACTIVE", "INVALID_POLICY"):
            if not isinstance(version, str) or not version.strip():
                raise ValueError
        elif status not in ("NO_POLICY", "MULTIPLE_POLICIES") or version is not None:
            raise ValueError
        as_of, daily, monthly = _periods(data)
        if status == "ACTIVE":
            if daily.limit is None:
                raise ValueError
        elif daily.limit is not None or monthly.limit is not None:
            raise ValueError
        return cls(as_of, daily, monthly, status, version)


@dataclass(frozen=True)
class OrganizationRefundBudget:
    as_of: datetime
    daily: RefundBudgetPeriod
    monthly: RefundBudgetPeriod
    version: int

    @classmethod
    def _parse(cls, data: Any) -> "OrganizationRefundBudget":
        if not isinstance(data, dict) or data.keys() != {field.name for field in fields(cls)}:
            raise ValueError
        if type(data["version"]) is not int or data["version"] < 1:
            raise ValueError
        return cls(*_periods(data), data["version"])
