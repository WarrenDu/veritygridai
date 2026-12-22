"""Server-owned tool contracts. Tenant registrations select an exact version."""

from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session


class SideEffect(StrEnum):
    READ_ONLY = "read_only"
    WRITE = "write"
    FINANCIAL = "financial"


class Adapter(StrEnum):
    ORDER_STATUS = "order_status"
    # The existing gateway owns dispatch, reservations and downstream recovery.
    REFUND = "refund"


class ToolInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)


OrderID = Annotated[str, StringConstraints(strict=True, pattern=r"^ORDER-[0-9]{1,12}$")]


class OrderStatusInputV1(ToolInput):
    order_id: OrderID


class RefundInputV1(ToolInput):
    order_id: OrderID
    amount: str = Field(pattern=r"^[0-9]{1,9}(\.[0-9]{1,2})?$")

    @field_validator("amount")
    @classmethod
    def positive_amount(cls, value: str) -> str:
        if Decimal(value) <= 0:
            raise ValueError("Refund amount must be positive.")
        return value


class ToolContract(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    # The stable name is also the exact permission key in existing agent policies.
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=200)
    version: str = Field(pattern=r"^[1-9][0-9]*$", max_length=50)
    inputs: type[ToolInput]
    side_effect: SideEffect
    adapter: Adapter


REFUND_V1 = ToolContract(
    name="issue_refund", version="1", inputs=RefundInputV1,
    side_effect=SideEffect.FINANCIAL, adapter=Adapter.REFUND,
)

ORDER_STATUS_V1 = ToolContract(
    name="get_order_status", version="1", inputs=OrderStatusInputV1,
    side_effect=SideEffect.READ_ONLY, adapter=Adapter.ORDER_STATUS,
)


def _index(*contracts: ToolContract):
    index = {}
    for contract in contracts:
        key = (contract.name, contract.version)
        if key in index:
            raise ValueError("Duplicate tool contract")
        index[key] = contract
    return MappingProxyType(index)


_CONTRACTS = _index(REFUND_V1, ORDER_STATUS_V1)


def get_contract(name: str, version: str) -> ToolContract | None:
    return _CONTRACTS.get((name, version))


def resolve_tool(db: Session, organization_id: str, name: str) -> ToolContract | None:
    """Check availability only. The gateway still requires authenticated policy grants."""
    # Offline adapter checks import contracts without loading gateway database settings.
    from .models import RegisteredTool

    versions = db.scalars(select(RegisteredTool.version).where(
        RegisteredTool.organization_id == organization_id,
        RegisteredTool.name == name,
        RegisteredTool.active.is_(True),
    ).limit(2)).all()
    if len(versions) != 1:
        return None
    return get_contract(name, versions[0])
