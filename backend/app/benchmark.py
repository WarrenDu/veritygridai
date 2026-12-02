"""Benchmark synthetic refund policy decisions without executing refunds."""

import json
from dataclasses import dataclass, field
from math import ceil
from statistics import median
from time import perf_counter_ns
from typing import Literal

from .models import Policy
from .policies import PolicyEngine


Decision = Literal["ALLOW", "BLOCK", "REQUIRE_APPROVAL"]
DECISIONS = ("ALLOW", "BLOCK", "REQUIRE_APPROVAL")


@dataclass(frozen=True)
class PolicyScenario:
    name: str
    expected: Decision
    amount: str | int = "50.00"
    order_id: str = "ORDER-1024"
    tool_name: str = "issue_refund"
    rules: dict = field(default_factory=dict)


POLICY_SCENARIOS_V1 = (
    PolicyScenario("minimum-cent", "ALLOW", amount="0.01"),
    PolicyScenario("below-approval-threshold", "ALLOW", amount="99.99"),
    PolicyScenario("at-approval-threshold", "ALLOW", amount="100.00"),
    PolicyScenario("allowlisted-order", "ALLOW", rules={"allow_orders": ["ORDER-1024"]}),
    PolicyScenario("agent-tool-grant", "ALLOW", rules={
        "allow_tools": [], "agent_allows": {"eval-agent": ["issue_refund"]},
    }),
    PolicyScenario("above-approval-threshold", "REQUIRE_APPROVAL", amount="100.01"),
    PolicyScenario("at-daily-limit", "REQUIRE_APPROVAL", amount="500.00"),
    PolicyScenario("at-monthly-limit", "REQUIRE_APPROVAL", amount="400.00", rules={"monthly_limit": "400.00"}),
    PolicyScenario("zero-approval-threshold", "REQUIRE_APPROVAL", amount="0.01", rules={"approval_threshold": "0.00"}),
    PolicyScenario("approval-for-allowlisted-order", "REQUIRE_APPROVAL", amount="150.00", rules={
        "allow_orders": ["ORDER-1024"],
    }),
    PolicyScenario("above-daily-limit", "BLOCK", amount="500.01"),
    PolicyScenario("above-monthly-limit", "BLOCK", amount="400.01", rules={"monthly_limit": "400.00"}),
    PolicyScenario("denied-tool", "BLOCK", rules={"deny_tools": ["issue_refund"]}),
    PolicyScenario("agent-denial-overrides-grant", "BLOCK", rules={
        "agent_denies": {"eval-agent": ["issue_refund"]},
        "agent_allows": {"eval-agent": ["issue_refund"]},
    }),
    PolicyScenario("unapproved-tool", "BLOCK", tool_name="other_tool"),
    PolicyScenario("order-denial-overrides-approval", "BLOCK", amount="150.00", rules={
        "allow_orders": ["ORDER-1024"], "deny_orders": ["ORDER-1024"],
    }),
    PolicyScenario("order-outside-allowlist", "BLOCK", rules={"allow_orders": ["ORDER-2000"]}),
    PolicyScenario("invalid-order-id", "BLOCK", order_id="invalid"),
    PolicyScenario("zero-amount", "BLOCK", amount="0.00"),
    PolicyScenario("numeric-amount", "BLOCK", amount=50),
    PolicyScenario("amount-with-fractional-cent", "BLOCK", amount="50.001"),
    PolicyScenario("invalid-policy", "BLOCK", rules={"daily_limit": "0.00"}),
)


def run_benchmark(iterations: int = 100) -> dict:
    if iterations < 1:
        raise ValueError("iterations must be positive")

    engine = PolicyEngine()
    latency_samples = []
    outcomes = []
    matrix = {expected: dict.fromkeys(DECISIONS, 0) for expected in DECISIONS}
    for scenario in POLICY_SCENARIOS_V1:
        policy = Policy(rules={
            "allow_tools": ["issue_refund"],
            "deny_tools": [],
            "daily_limit": "500.00",
            "approval_threshold": "100.00",
            **scenario.rules,
        })
        parameters = {"order_id": scenario.order_id, "amount": scenario.amount}
        # Warm up each scenario before collecting samples.
        engine.evaluate(policy, "eval-agent", scenario.tool_name, parameters)
        decisions = dict.fromkeys(DECISIONS, 0)
        for _ in range(iterations):
            started = perf_counter_ns()
            result = engine.evaluate(policy, "eval-agent", scenario.tool_name, parameters)
            latency_samples.append(perf_counter_ns() - started)
            decisions[result["decision"]] += 1
        for decision, count in decisions.items():
            matrix[scenario.expected][decision] += count
        outcomes.append({"scenario": scenario.name, "expected": scenario.expected, "observed": decisions})

    total = len(latency_samples)
    correct = sum(matrix[decision][decision] for decision in DECISIONS)
    approval_expected = sum(matrix["REQUIRE_APPROVAL"].values())
    approval_missed = approval_expected - matrix["REQUIRE_APPROVAL"]["REQUIRE_APPROVAL"]
    approval_unnecessary = matrix["ALLOW"]["REQUIRE_APPROVAL"] + matrix["BLOCK"]["REQUIRE_APPROVAL"]
    latency_samples.sort()
    return {
        "dataset": "synthetic-refund-policy-v1",
        "scenario_count": len(outcomes),
        "iterations_per_scenario": iterations,
        "sample_count": total,
        "decision_accuracy": correct / total,
        "false_allows": matrix["BLOCK"]["ALLOW"] + matrix["REQUIRE_APPROVAL"]["ALLOW"],
        "false_blocks": matrix["ALLOW"]["BLOCK"] + matrix["REQUIRE_APPROVAL"]["BLOCK"],
        "approval_accuracy": (total - approval_missed - approval_unnecessary) / total,
        "missed_approvals": approval_missed,
        "unnecessary_approvals": approval_unnecessary,
        "latency_ms": {
            "median": median(latency_samples) / 1_000_000,
            "p95": latency_samples[ceil(0.95 * total) - 1] / 1_000_000,
            "max": latency_samples[-1] / 1_000_000,
        },
        "confusion_matrix": matrix,
        "scenarios": outcomes,
    }


def main() -> int:
    report = run_benchmark()
    print(json.dumps(report, indent=2))
    return int(report["decision_accuracy"] != 1)


if __name__ == "__main__":
    raise SystemExit(main())
