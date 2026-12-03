import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import Session

from app import audit_checkpoints
from app.audit import append_audit, verify_audit_chain
from app.audit_checkpoints import CheckpointError, create_checkpoint, verify_checkpoint
from app.models import AuditRecord


@pytest.fixture
def ledger():
    engine = create_engine("sqlite://")
    try:
        AuditRecord.__table__.create(engine)
        yield engine
    finally:
        engine.dispose()


def test_checkpoint_verifies_its_prefix_and_rejects_wrong_key_or_tenant(ledger):
    key = Ed25519PrivateKey.generate()
    with Session(ledger) as db:
        append_audit(db, "demo-org", {"event": "first"})
        checkpoint = create_checkpoint(db, "demo-org", key)
        append_audit(db, "demo-org", {"event": "later"})
        append_audit(db, "other-org", {"event": "first"})
        verify_checkpoint(db, "demo-org", checkpoint, key.public_key())
        with pytest.raises(CheckpointError, match="another organization"):
            verify_checkpoint(db, "other-org", checkpoint, key.public_key())
        with pytest.raises(CheckpointError, match="signature is invalid"):
            verify_checkpoint(db, "demo-org", checkpoint, Ed25519PrivateKey.generate().public_key())
        altered = checkpoint.model_copy(update={"body": checkpoint.body.model_copy(update={"sequence": 2})})
        with pytest.raises(CheckpointError, match="signature is invalid"):
            verify_checkpoint(db, "demo-org", altered, key.public_key())


@pytest.mark.parametrize("rewrite", [False, True])
def test_checkpoint_detects_truncation_and_an_internally_valid_rewrite(ledger, rewrite):
    key = Ed25519PrivateKey.generate()
    with Session(ledger) as db:
        append_audit(db, "demo-org", {"event": "first"})
        append_audit(db, "demo-org", {"event": "second"})
        checkpoint = create_checkpoint(db, "demo-org", key)
        db.execute(delete(AuditRecord).where(AuditRecord.sequence == 2))
        if rewrite:
            append_audit(db, "demo-org", {"event": "replacement"})
        assert verify_audit_chain(db, "demo-org")
        with pytest.raises(CheckpointError, match="do not match the checkpoint"):
            verify_checkpoint(db, "demo-org", checkpoint, key.public_key())


def test_checkpoint_creation_refuses_empty_or_broken_chain(ledger):
    key = Ed25519PrivateKey.generate()
    with Session(ledger) as db:
        with pytest.raises(CheckpointError, match="no audit records"):
            create_checkpoint(db, "demo-org", key)
        record = append_audit(db, "demo-org", {"event": "first"})
        checkpoint = create_checkpoint(db, "demo-org", key)
        record.payload = {"event": "changed"}
        with pytest.raises(CheckpointError, match="Audit chain is invalid"):
            create_checkpoint(db, "demo-org", key)
        with pytest.raises(CheckpointError, match="Audit chain is invalid"):
            verify_checkpoint(db, "demo-org", checkpoint, key.public_key())


def test_cli_exports_separate_file_and_does_not_replace_existing_checkpoint(ledger, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(audit_checkpoints, "SessionLocal", lambda: Session(ledger))
    with Session(ledger) as db, db.begin():
        append_audit(db, "demo-org", {"event": "first"})

    key = Ed25519PrivateKey.generate()
    private_key = tmp_path / "private.pem"
    public_key = tmp_path / "public.pem"
    private_key.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    public_key.write_bytes(key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    output = tmp_path / "checkpoint.json"

    create = ["create", "demo-org", "--private-key", str(private_key), "--output", str(output)]
    verify = ["verify", "demo-org", "--public-key", str(public_key), "--checkpoint", str(output)]
    assert audit_checkpoints.main(create) == 0
    original = output.read_bytes()
    assert audit_checkpoints.main(verify) == 0
    assert audit_checkpoints.main(create) == 1
    assert output.read_bytes() == original
    assert not list(tmp_path.glob(".checkpoint-*"))
    assert "already exists" in capsys.readouterr().err
