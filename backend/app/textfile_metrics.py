"""Atomic gauge snapshots for the node exporter textfile collector."""

from pathlib import Path
import tempfile


def publish_gauges(
    directory: Path, prefix: str, values: dict[str, int], *, descriptions: dict[str, str] | None = None,
) -> None:
    """Use fixed application-defined names, never tenant or request identifiers."""
    stream = tempfile.NamedTemporaryFile(dir=directory, delete=False, mode="w", encoding="ascii", newline="\n")
    temporary = Path(stream.name)
    try:
        with stream:
            for name, value in values.items():
                metric = f"{prefix}_{name}"
                if descriptions is not None:
                    stream.write(f"# HELP {metric} {descriptions[name]}\n")
                stream.write(f"# TYPE {metric} gauge\n{metric} {value}\n")
        temporary.chmod(0o644)
        temporary.replace(directory / f"{prefix}.prom")
    finally:
        temporary.unlink(missing_ok=True)
