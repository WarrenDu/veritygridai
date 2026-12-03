from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from .models import ExecutionRecord


def recorded_refund(execution: ExecutionRecord) -> dict:
    return execution.result.get("tool_result", execution.result)


def utc_midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=timezone.utc)


@dataclass
class RefundSpending:
    as_of: datetime
    daily: Decimal = Decimal(0)
    monthly: Decimal = Decimal(0)

    @property
    def day(self) -> date:
        return self.as_of.astimezone(timezone.utc).date()

    @property
    def month_start(self) -> date:
        return self.day.replace(day=1)

    def add(self, amount: Decimal, executed_at: datetime) -> None:
        if executed_at.tzinfo is not None:
            executed_at = executed_at.astimezone(timezone.utc)
        execution_day = executed_at.date()
        if execution_day == self.day:
            self.daily += amount
        if self.month_start <= execution_day <= self.day:
            self.monthly += amount

    @property
    def daily_reset(self) -> datetime:
        return utc_midnight(self.day + timedelta(days=1))

    @property
    def monthly_reset(self) -> datetime:
        next_month = (self.month_start + timedelta(days=31)).replace(day=1)
        return utc_midnight(next_month)
