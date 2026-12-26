"""Run the documented entry points against a fresh backend for every scenario."""

import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[3]


def run_example(script, tmp_path, choice=""):
    # Exercise isolation even when the parent environment configures another deployment.
    external = tmp_path / "external.db"
    env = dict(os.environ, VERITYGRID_DATABASE_URL=f"sqlite:///{external.as_posix()}",
               VERITYGRID_MODE="production", VERITYGRID_OPERATOR_IDENTITIES="not-a-demo-identity",
               VERITYGRID_DEMO_REVIEWER_TOKEN="private-test-token")
    result = subprocess.run(
        [sys.executable, str(ROOT / "examples" / script)], env=env, text=True,
        input=choice + "\n", capture_output=True, timeout=30,
    )
    assert not external.exists()
    assert "private-test-token" not in result.stdout + result.stderr
    assert "demo-approval-key" not in result.stdout + result.stderr
    return result


def test_read_tool_registry_example(tmp_path):
    result = run_example("read_tool_registry.py", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "Settings version 1, execution paused = False" in result.stdout
    assert "get_order_status v1 (read_only), active = True" in result.stdout
    assert "issue_refund v1 (financial), active = True" in result.stdout


def test_read_refund_holds_example(tmp_path):
    result = run_example("read_refund_holds.py", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "Organization holds: 2" in result.stdout
    assert "Open reservation: $50.25 for agent-permitted" in result.stdout
    assert "Refund outcome remains unknown." in result.stdout
    assert "local-hold" not in result.stdout


def test_read_policy_example(tmp_path):
    result = run_example("read_policy.py", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "Agent credential status: LEGACY" in result.stdout
    assert "Contract: synthetic-refund v1" in result.stdout
    assert "SIMULATION $50.00: ALLOW" in result.stdout
    assert "SIMULATION $150.00: REQUIRE_APPROVAL" in result.stdout
    assert "Order access ORDER-1024: ALLOW (POLICY_ALLOW)" in result.stdout
    assert "Order access ORDER-2000: BLOCK (UNAUTHORIZED_RESOURCE)" in result.stdout
    assert "Preview get_order_status ORDER-2000: ALLOW" in result.stdout
    assert "Preview issue_refund ORDER-2000: BLOCK" in result.stdout
    assert "No audit events recorded." in result.stdout


def test_order_status_example(tmp_path):
    result = run_example("read_order_status.py", tmp_path)
    assert result.returncode == 0, result.stderr
    assert "ORDER-1024: shipped" in result.stdout
    assert "Exact retry returned the same execution ID." in result.stdout
    assert "ORDER-2000: UNAUTHORIZED_RESOURCE" in result.stdout


@pytest.mark.parametrize("choice", ["approve", "reject"])
def test_review_order_status_example(tmp_path, choice):
    result = run_example("review_order_status.py", tmp_path, choice)
    assert result.returncode == 0, result.stderr
    assert "ORDER-1024 | EFFECT_APPROVAL_REQUIRED" in result.stdout
    assert ("shipped" in result.stdout) == (choice == "approve")
    assert "Further access: BLOCKED" in result.stdout
    expected = "APPROVED, consumed = True" if choice == "approve" else "REJECTED, consumed = False"
    assert f"Review history: {expected}" in result.stdout


@pytest.mark.parametrize("choice", ["approve", "reject", "invalid"])
def test_review_refund_example(tmp_path, choice):
    result = run_example("review_refund.py", tmp_path, choice)
    assert "Pending approvals before review: 1" in result.stdout, result.stderr
    if choice != "invalid":
        assert "Pending approvals after review: 0" in result.stdout, result.stderr
    assert "Restricted agent: BLOCK (EXPLICIT_TOOL_DENY)" in result.stdout, result.stderr
    assert "ORDER-1024 | $150.00 | HUMAN_APPROVAL_REQUIRED" in result.stdout
    if choice == "invalid":
        assert result.returncode != 0 and "No review submitted" in result.stderr
        assert "SUCCEEDED" not in result.stdout
        return
    assert result.returncode == 0, result.stderr
    if choice == "approve":
        assert "Approval activity: APPROVED" in result.stdout
        assert "Exact retry: SUCCEEDED" in result.stdout
        assert "Refund evidence: VERIFIED" in result.stdout
        assert "Recorded executions: 1" in result.stdout
        assert "Agent daily spending: $150.00" in result.stdout
        assert "Organization daily spending: $150.00" in result.stdout
    else:
        assert "Approval activity: REJECTED" in result.stdout
        assert "Rejected retry: BLOCKED (INVALID_APPROVAL)" in result.stdout
        assert "Recorded executions: 0" in result.stdout
        assert "Agent daily spending: $0.00" in result.stdout
        assert "Organization daily spending: $0.00" in result.stdout
