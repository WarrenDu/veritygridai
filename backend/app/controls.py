import re

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .models import OrganizationControl


def read_organization_control(db: Session, organization_id: str) -> OrganizationControl | None:
    try:
        # A control-table error can abort a PostgreSQL statement. Isolate it
        # so the caller can still record a block when the audit store is usable.
        with db.begin_nested():
            control = db.scalar(select(OrganizationControl).where(
                OrganizationControl.organization_id == organization_id,
                OrganizationControl.execution_paused.in_((False, True)),
            ))
    except (SQLAlchemyError, ValueError, TypeError):
        return None
    if control is None or type(control.version) is not int or control.version < 1 or control.updated_at is None:
        return None
    for limit in (control.daily_refund_limit, control.monthly_refund_limit):
        if limit is not None and (
            not isinstance(limit, str) or not re.fullmatch(r"(0|[1-9][0-9]{0,15})\.[0-9]{2}", limit)
            or limit == "0.00"
        ):
            return None
    return control
