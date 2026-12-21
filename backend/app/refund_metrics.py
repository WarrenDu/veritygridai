"""Publish refund queue counts without loading database or adapter configuration."""

from datetime import datetime
from pathlib import Path

from .textfile_metrics import publish_gauges


def publish_metrics(directory: Path, summary: dict, completed_at: datetime) -> None:
    """Publish a complete demo-wide snapshot for the node exporter textfile collector."""
    values = {
        "last_completed_timestamp_seconds": int(completed_at.timestamp()),
        "pending_holds": summary["holds"],
        "pending_events": summary["events"],
        "due": summary["due"],
        "needs_review": summary["needs_review"],
    }
    publish_gauges(directory, "veritygrid_refund", values)
