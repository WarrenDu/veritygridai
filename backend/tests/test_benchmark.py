from app import benchmark


def test_refund_policy_benchmark():
    report = benchmark.run_benchmark(iterations=2)
    matrix = report["confusion_matrix"]
    assert report["sample_count"] == report["scenario_count"] * 2
    assert sum(sum(row.values()) for row in matrix.values()) == report["sample_count"]
    assert all(matrix[decision][decision] > 0 for decision in benchmark.DECISIONS)
    assert report["decision_accuracy"] == report["approval_accuracy"] == 1
    assert report["false_allows"] == report["false_blocks"] == 0
    latency = report["latency_ms"]
    assert 0 <= latency["median"] <= latency["p95"] <= latency["max"]


def test_benchmark_counts_decision_errors(monkeypatch):
    evaluate = benchmark.PolicyEngine.evaluate
    wrong_decisions = {"ALLOW": "BLOCK", "BLOCK": "REQUIRE_APPROVAL", "REQUIRE_APPROVAL": "ALLOW"}

    def evaluate_incorrectly(*args):
        result = evaluate(*args)
        return {**result, "decision": wrong_decisions[result["decision"]]}

    monkeypatch.setattr(benchmark.PolicyEngine, "evaluate", evaluate_incorrectly)
    report = benchmark.run_benchmark(iterations=1)
    assert report["decision_accuracy"] == 0
    assert report["false_blocks"] == 5
    assert report["false_allows"] == report["missed_approvals"] == 5
    assert report["unnecessary_approvals"] == 12
    assert report["approval_accuracy"] == 5 / 22
