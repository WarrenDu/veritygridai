"""Read-only organization activity and budget snapshots."""

from dataclasses import dataclass, fields
from datetime import date, timedelta
from typing import Any

from .budgets import OrganizationRefundBudget


def _count(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise ValueError
    return value


@dataclass(frozen=True)
class ActivityDay:
    date: date
    allowed: int
    blocked: int
    review: int

    @classmethod
    def _parse(cls, row: Any, expected: date) -> "ActivityDay":
        if not isinstance(row, dict) or row.keys() != {field.name for field in fields(cls)}:
            raise ValueError
        if row["date"] != expected.isoformat():
            raise ValueError
        return cls(expected, _count(row["allowed"]), _count(row["blocked"]), _count(row["review"]))


@dataclass(frozen=True)
class OrganizationOverview:
    activity: tuple[ActivityDay, ...]
    active_agents: int
    pending_approvals: int
    execution_paused: bool
    budget: OrganizationRefundBudget

    @classmethod
    def _parse(cls, data: Any, days: int) -> "OrganizationOverview":
        if not isinstance(data, dict) or data.keys() != {field.name for field in fields(cls)}:
            raise ValueError
        rows = data["activity"]
        if not isinstance(rows, list) or len(rows) != days or type(data["execution_paused"]) is not bool:
            raise ValueError
        budget = OrganizationRefundBudget._parse(data["budget"])
        # Anchor the window to the gateway clock, including across UTC midnight.
        first = budget.as_of.date() - timedelta(days=days - 1)
        activity = tuple(ActivityDay._parse(row, first + timedelta(days=i)) for i, row in enumerate(rows))
        return cls(activity, _count(data["active_agents"]), _count(data["pending_approvals"]),
                   data["execution_paused"], budget)
