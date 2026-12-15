"""Publish refund queue counts without loading database or adapter configuration."""

import tempfile
from datetime import datetime
from pathlib import Path


def publish_metrics(directory: Path, summary: dict, completed_at: datetime) -> None:
    """Publish a complete demo-wide snapshot for the node exporter textfile collector."""
    values = {
        "last_completed_timestamp_seconds": int(completed_at.timestamp()),
        "pending_holds": summary["holds"],
        "pending_events": summary["events"],
        "due": summary["due"],
        "needs_review": summary["needs_review"],
    }
    stream = tempfile.NamedTemporaryFile(dir=directory, delete=False, mode="w", encoding="ascii", newline="\n")
    temporary = Path(stream.name)
    try:
        with stream:
            for name, value in values.items():
                stream.write(f"# TYPE veritygrid_refund_{name} gauge\nveritygrid_refund_{name} {value}\n")
        temporary.chmod(0o644)
        temporary.replace(directory / "veritygrid_refund.prom")
    finally:
        temporary.unlink(missing_ok=True)
