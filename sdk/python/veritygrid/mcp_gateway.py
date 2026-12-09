"""Local MCP transport for VerityGrid's protected synthetic refund tools."""

import os
from typing import Any

from mcp.server.fastmcp import FastMCP

from . import VerityGrid


def create_server(client: VerityGrid) -> FastMCP:
    server = FastMCP("VerityGrid")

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
