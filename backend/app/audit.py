import hashlib
import json

from sqlalchemy.orm import Session

from .models import AuditRecord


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
    previous_hash = "0" * 64 if last is None else last.record_hash
    canonical = json.dumps(
        {"sequence": sequence, "organization_id": organization_id, "payload": payload, "previous_hash": previous_hash},
        sort_keys=True,
        separators=(",", ":"),
    )
    record_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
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
    records = (
        db.query(AuditRecord)
        .filter(AuditRecord.organization_id == organization_id)
        .order_by(AuditRecord.sequence.asc())
        .all()
    )
    previous = "0" * 64
    for sequence, record in enumerate(records, start=1):
        if record.sequence != sequence:
            return False
        canonical = json.dumps(
            {
                "sequence": record.sequence,
                "organization_id": record.organization_id,
                "payload": record.payload,
                "previous_hash": previous,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        expected = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if record.previous_hash != previous or record.record_hash != expected:
            return False
        previous = record.record_hash
    return True
