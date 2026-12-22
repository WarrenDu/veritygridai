"""Local MCP transport for policy checks, synthetic order reads and refunds."""

import os
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from . import OrderStatusResult, SimulationResult, VerityGrid

OrderID = Annotated[str, Field(pattern=r"^ORDER-[0-9]{1,12}$")]


def create_server(client: VerityGrid) -> FastMCP:
    server = FastMCP("VerityGrid")

    @server.tool()
    def simulate_order_status(order_id: OrderID, tool_version: Literal["1"] = "1") -> SimulationResult:
        """Check order status access policy only. This never looks up an order or returns its status."""
        return client.simulate(tool="get_order_status", parameters={"order_id": order_id}, tool_version=tool_version)

    @server.tool()
    def get_order_status(
        order_id: OrderID,
        idempotency_key: Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")],
        tool_version: Literal["1"] = "1",
    ) -> OrderStatusResult:
        """Read a synthetic order through the gateway. Reuse the same key and order for a retry.

        Every attempt checks current access. Only SUCCEEDED confirms an order status.
        """
        return client.get_order_status(order_id=order_id, idempotency_key=idempotency_key, tool_version=tool_version)

    @server.tool()
    def simulate_refund(
        order_id: OrderID,
        amount: Annotated[str, Field(pattern=r"^[0-9]{1,9}(\.[0-9]{1,2})?$")],
        tool_version: Literal["1"] = "1",
    ) -> SimulationResult:
        """Dry-run refund v1 policy without recording a decision, requesting approval or executing.

        Supply a positive decimal string. ALLOW only indicates policy eligibility.
        """
        return client.simulate(
            tool="issue_refund", parameters={"order_id": order_id, "amount": amount}, tool_version=tool_version,
        )

    @server.tool()
    def verify_refund(order_id: str, amount: str) -> dict[str, Any]:
        """Evaluate a synthetic refund against policy. Supply amount as a decimal string."""
        return client.verify(tool="issue_refund", parameters={"order_id": order_id, "amount": amount}).data

    @server.tool()
    def execute_refund(
        order_id: str, amount: str, idempotency_key: str, approval_id: str | None = None,
    ) -> dict[str, Any]:
        """Submit a synthetic refund through policy and approval enforcement.

        Supply amount as a decimal string. Reuse the same key and inputs for an
        exact retry. If approval is required, use the ID approved by the operator.
        """
        return client.execute(
            tool="issue_refund", parameters={"order_id": order_id, "amount": amount},
            idempotency_key=idempotency_key, approval_id=approval_id,
        ).data

    return server


def main() -> None:
    required = (
        "VERITYGRID_AGENT_KEY", "VERITYGRID_ORGANIZATION_ID", "VERITYGRID_AGENT_ID", "VERITYGRID_SESSION_ID",
    )
    missing = [name for name in required if not os.environ.get(name, "").strip()]
    if missing:
        raise SystemExit(f"Missing MCP gateway configuration: {', '.join(missing)}")
    with VerityGrid(
        os.environ["VERITYGRID_AGENT_KEY"],
        organization_id=os.environ["VERITYGRID_ORGANIZATION_ID"],
        agent_id=os.environ["VERITYGRID_AGENT_ID"],
        session_id=os.environ["VERITYGRID_SESSION_ID"],
        base_url=os.environ.get("VERITYGRID_BASE_URL", "http://localhost:8000"),
    ) as client:
        create_server(client).run(transport="stdio")


if __name__ == "__main__":
    main()
