import hashlib
import json
from collections.abc import Callable
from contextlib import closing

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import AuditRecord


GENESIS_HASH = "0" * 64


def _record_digest(organization_id: str, sequence: int, payload: dict, previous_hash: str) -> str:
    canonical = json.dumps(
        {"sequence": sequence, "organization_id": organization_id, "payload": payload, "previous_hash": previous_hash},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def append_audit(
    db: Session, organization_id: str, payload: dict, *, operator_id: str | None = None,
) -> AuditRecord:
    if operator_id is not None:
        payload = {**payload, "operator_id": operator_id}
    last = (
        db.query(AuditRecord)
        .filter(AuditRecord.organization_id == organization_id)
        .order_by(AuditRecord.sequence.desc())
        .first()
    )
    sequence = 1 if last is None else last.sequence + 1
    previous_hash = GENESIS_HASH if last is None else last.record_hash
    record_hash = _record_digest(organization_id, sequence, payload, previous_hash)
    record = AuditRecord(
        organization_id=organization_id,
        sequence=sequence,
        payload=payload,
        previous_hash=previous_hash,
        record_hash=record_hash,
    )
    db.add(record)
    db.flush()
    return record


def verify_audit_chain(db: Session, organization_id: str) -> bool:
    return verified_audit_head(db, organization_id) is not None


def verified_audit_head(
    db: Session, organization_id: str, *, through_sequence: int | None = None,
    visit: Callable[[int, dict], None] | None = None,
) -> tuple[int, str] | None:
    """Return the verified head or None. Discard any visitor results if verification fails."""
    query = select(AuditRecord.sequence, AuditRecord.payload, AuditRecord.previous_hash, AuditRecord.record_hash).where(
        AuditRecord.organization_id == organization_id,
    )
    if through_sequence is not None:
        query = query.where(AuditRecord.sequence <= through_sequence)
    sequence, previous = 0, GENESIS_HASH
    with closing(db.execute(query.order_by(AuditRecord.sequence).execution_options(yield_per=500))) as records:
        for record in records:
            sequence += 1
            expected = _record_digest(organization_id, sequence, record.payload, previous)
            if record.sequence != sequence or record.previous_hash != previous or record.record_hash != expected:
                return None
            previous = record.record_hash
            if visit is not None:
                visit(sequence, record.payload)
    return sequence, previous
