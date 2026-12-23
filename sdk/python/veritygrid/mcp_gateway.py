"""Local MCP transport for policy checks, synthetic order reads and refunds."""

import os
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from . import OrderStatusResult, SimulationResult, VerityGrid

OrderID = Annotated[str, Field(pattern=r"^ORDER-[0-9]{1,12}$")]
ReadKey = Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]
_MAX_READ_REVIEWS = 128
_REVIEW_TTL_SECONDS = 15 * 60


@dataclass(frozen=True)
class ReadReviewResult:
    decision: Literal["REQUIRE_APPROVAL", "ALLOW", "BLOCK"]
    execution_status: Literal["BLOCKED", "SUCCEEDED"]
    reason_codes: list[str]
    order_status: Literal["processing", "shipped"] | None = None


def _register_read_reviews(server: FastMCP, client: VerityGrid) -> None:
    # This stdio process serves one configured identity. The gateway alone
    # decides whether an approval is current and consumes it atomically.
    reviews: dict[tuple[str, str], tuple[str, float]] = {}
    lock = Lock()

    @server.tool()
    def request_order_status_approval(
        order_id: OrderID, idempotency_key: ReadKey, tool_version: Literal["1"] = "1",
    ) -> ReadReviewResult:
        """Request human review without reading the order. Reuse the key for the same request.

        REQUIRE_APPROVAL means wait for a reviewer before calling get_reviewed_order_status.
        """
        result = client.request_order_status_approval(
            order_id=order_id, idempotency_key=idempotency_key, tool_version=tool_version,
        )
        if result.decision == "BLOCK":
            return ReadReviewResult("BLOCK", "BLOCKED", result.data["reason_codes"])
        assert result.approval_id is not None
        with lock:
            # Bound retained references even when a caller abandons reviews.
            reviews.pop((order_id, idempotency_key), None)
            if len(reviews) >= _MAX_READ_REVIEWS:
                del reviews[next(iter(reviews))]
            reviews[order_id, idempotency_key] = (result.approval_id, monotonic() + _REVIEW_TTL_SECONDS)
        return ReadReviewResult("REQUIRE_APPROVAL", "BLOCKED", [])

    @server.tool()
    def get_reviewed_order_status(
        order_id: OrderID, idempotency_key: ReadKey, tool_version: Literal["1"] = "1",
    ) -> ReadReviewResult:
        """After human approval, use the original order and key for one lookup. Never retry automatically."""
        key = (order_id, idempotency_key)
        with lock:
            entry = reviews.get(key)
            if entry is None or entry[1] <= monotonic():
                reviews.pop(key, None)
                return ReadReviewResult("BLOCK", "BLOCKED", ["READ_REVIEW_NOT_FOUND"])
        result = client.get_order_status(
            order_id=order_id, idempotency_key=idempotency_key, tool_version=tool_version, approval_id=entry[0],
        )
        if result.execution_status == "SUCCEEDED":
            with lock:
                if reviews.get(key) == entry:
                    del reviews[key]
        return ReadReviewResult(result.decision, result.execution_status, result.reason_codes, result.order_status)


def create_server(
    client: VerityGrid, *, enable_read_reviews: bool = False, simulation_only: bool = False,
) -> FastMCP:
    server = FastMCP("VerityGrid")

    @server.tool()
    def simulate_order_status(order_id: OrderID, tool_version: Literal["1"] = "1") -> SimulationResult:
        """Check order status access policy only. This never looks up an order or returns its status."""
        return client.simulate(tool="get_order_status", parameters={"order_id": order_id}, tool_version=tool_version)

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

    if simulation_only:
        return server

    if enable_read_reviews:
        _register_read_reviews(server, client)

    @server.tool()
    def get_order_status(
        order_id: OrderID,
        idempotency_key: ReadKey,
        tool_version: Literal["1"] = "1",
    ) -> OrderStatusResult:
        """Read a synthetic order through the gateway. Reuse the same key and order for a retry.

        Every attempt checks current access. Only SUCCEEDED confirms an order status.
        """
        return client.get_order_status(order_id=order_id, idempotency_key=idempotency_key, tool_version=tool_version)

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
    simulation_only = os.environ.get("VERITYGRID_MCP_SIMULATION_ONLY", "0")
    if simulation_only not in ("0", "1"):
        raise SystemExit("VERITYGRID_MCP_SIMULATION_ONLY must be 0 or 1")
    with VerityGrid(
        os.environ["VERITYGRID_AGENT_KEY"],
        organization_id=os.environ["VERITYGRID_ORGANIZATION_ID"],
        agent_id=os.environ["VERITYGRID_AGENT_ID"],
        session_id=os.environ["VERITYGRID_SESSION_ID"],
        base_url=os.environ.get("VERITYGRID_BASE_URL", "http://localhost:8000"),
    ) as client:
        create_server(
            client, enable_read_reviews=os.environ.get("VERITYGRID_MCP_READ_REVIEWS") == "1",
            simulation_only=simulation_only == "1",
        ).run(transport="stdio")


if __name__ == "__main__":
    main()
