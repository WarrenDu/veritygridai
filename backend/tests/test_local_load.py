import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("endpoint", ["metrics", "simulate", "verify"])
def test_burst_is_disposable_and_preserves_tenant_evidence(tmp_path, endpoint):
    external = tmp_path / "external.db"
    env = dict(os.environ, VERITYGRID_MODE="production", VERITYGRID_REDIS_URL="redis://invalid",
               VERITYGRID_DATABASE_URL="sqlite:///" + external.as_posix(),
               VERITYGRID_OPERATOR_IDENTITIES="private-marker")
    result = subprocess.run(
        [sys.executable, "-m", "benchmarks.local_load", endpoint, "--rows", "10"],
        cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, text=True, timeout=60,
    )
    assert not external.exists()
    assert "private-marker" not in result.stdout + result.stderr
    assert result.returncode == 0, result.stderr + result.stdout
    report = json.loads(result.stdout)
    assert report["endpoint"] == endpoint and not report["errors"] and report["error_rate"] == 0
    assert report["requests"] == (1 if endpoint == "metrics" else 10)
    latency = report["latency_ms"]
    assert 0 < latency["p50"] <= latency["p95"] <= latency["p99"]
    if endpoint == "metrics":
        assert report["query_plan"] and report["peak_python_bytes"] > 0
