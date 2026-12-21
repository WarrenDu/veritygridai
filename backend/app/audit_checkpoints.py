"""Create and verify audit checkpoints using offline Ed25519 keys."""

import argparse
import json
import os
import sys
from getpass import getpass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key, load_pem_public_key
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .audit import verified_audit_head
from .db import SessionLocal
from .models import utcnow


class CheckpointError(ValueError):
    """A checkpoint could not be created or verified."""


class CheckpointBody(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal["veritygrid-audit-checkpoint-v1"]
    organization_id: Annotated[str, Field(min_length=1, max_length=36)]
    sequence: Annotated[int, Field(strict=True, gt=0)]
    record_hash: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    created_at: AwareDatetime

    def signing_bytes(self) -> bytes:
        return json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode("utf-8")


class SignedCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    body: CheckpointBody
    signature: Annotated[str, Field(pattern=r"^[0-9a-f]{128}$")]


def create_checkpoint(db: Session, organization_id: str, key: Ed25519PrivateKey) -> SignedCheckpoint:
    head = verified_audit_head(db, organization_id)
    if head is None:
        raise CheckpointError("Audit chain is invalid")
    sequence, record_hash = head
    if sequence == 0:
        raise CheckpointError("Organization has no audit records to checkpoint")
    body = CheckpointBody(
        format="veritygrid-audit-checkpoint-v1",
        organization_id=organization_id,
        sequence=sequence,
        record_hash=record_hash,
        created_at=utcnow(),
    )
    return SignedCheckpoint(body=body, signature=key.sign(body.signing_bytes()).hex())


def _verify_signature(
    organization_id: str, checkpoint: SignedCheckpoint, key: Ed25519PublicKey,
) -> None:
    body = checkpoint.body
    if body.organization_id != organization_id:
        raise CheckpointError("Checkpoint belongs to another organization")
    try:
        key.verify(bytes.fromhex(checkpoint.signature), body.signing_bytes())
    except InvalidSignature:
        raise CheckpointError("Checkpoint signature is invalid") from None


def verify_checkpoint(
    db: Session, organization_id: str, checkpoint: SignedCheckpoint, key: Ed25519PublicKey,
) -> None:
    _verify_signature(organization_id, checkpoint, key)
    _verify_prefix(db, organization_id, checkpoint.body)


def _verify_prefix(db: Session, organization_id: str, body: CheckpointBody) -> None:
    head = verified_audit_head(db, organization_id, through_sequence=body.sequence)
    if head is None:
        raise CheckpointError("Audit chain is invalid within the checkpointed records")
    if head != (body.sequence, body.record_hash):
        raise CheckpointError("Stored audit records do not match the checkpoint")


def _read_signing_key(path: Path) -> Ed25519PrivateKey:
    pem = path.read_bytes()
    try:
        key = load_pem_private_key(pem, password=None)
    except TypeError:
        if not sys.stdin.isatty():
            raise CheckpointError("An interactive terminal is required for an encrypted signing key") from None
        key = load_pem_private_key(pem, password=getpass("Signing key passphrase: ").encode())
    if not isinstance(key, Ed25519PrivateKey):
        raise CheckpointError("An Ed25519 private key is required")
    return key


def _read_verification_key(path: Path) -> Ed25519PublicKey:
    key = load_pem_public_key(path.read_bytes())
    if not isinstance(key, Ed25519PublicKey):
        raise CheckpointError("An Ed25519 public key is required")
    return key


class CheckpointSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    public_key: Path
    checkpoint: Path
    minimum_sequence: int = Field(strict=True, gt=0)


_sources = TypeAdapter(dict[str, object])


def configured_checkpoint(organization_id: str) -> CheckpointBody | None:
    """Authenticate the configured checkpoint. Callers must compare it to the stored history."""
    raw = os.environ.get("VERITYGRID_AUDIT_CHECKPOINTS")
    if not raw:
        return None
    try:
        sources = _sources.validate_json(raw)
        if organization_id not in sources:
            return None
        source = CheckpointSource.model_validate(sources[organization_id])
        if not source.public_key.is_absolute() or not source.checkpoint.is_absolute():
            raise ValueError("Absolute checkpoint paths required")
        key = _read_verification_key(source.public_key)
        checkpoint = SignedCheckpoint.model_validate_json(source.checkpoint.read_bytes())
    except (OSError, ValueError, TypeError, UnsupportedAlgorithm):
        raise ValueError("Checkpoint unavailable") from None
    if checkpoint.body.sequence < source.minimum_sequence:
        raise CheckpointError("Checkpoint below minimum sequence")
    _verify_signature(organization_id, checkpoint, key)
    return checkpoint.body


def checkpoint_summary(db: Session, organization_id: str) -> dict:
    """Compare an independently supplied checkpoint without exposing file paths or key material."""
    try:
        body = configured_checkpoint(organization_id)
        if body is None:
            return {"status": "not_configured"}
        _verify_prefix(db, organization_id, body)
    except CheckpointError:
        return {"status": "failed"}
    except ValueError:
        return {"status": "unavailable"}
    return {"status": "verified", "sequence": body.sequence, "signed_at": body.created_at.isoformat()}


def _write_checkpoint(path: Path, checkpoint: SignedCheckpoint) -> None:
    # Publish the complete file atomically without replacing an existing anchor.
    temp_path = None
    try:
        with NamedTemporaryFile(mode="wb", dir=path.parent, prefix=".checkpoint-", delete=False) as temp:
            temp_path = Path(temp.name)
            temp.write(checkpoint.model_dump_json(indent=2).encode("utf-8") + b"\n")
            temp.flush()
            os.fsync(temp.fileno())
        os.link(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="Sign the current audit chain head")
    create.add_argument("organization_id")
    create.add_argument("--private-key", type=Path, required=True)
    create.add_argument("--output", type=Path, required=True)
    verify = commands.add_parser("verify", help="Verify stored audit records through a signed checkpoint")
    verify.add_argument("organization_id")
    verify.add_argument("--public-key", type=Path, required=True)
    verify.add_argument("--checkpoint", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        with SessionLocal() as db:
            if args.command == "create":
                checkpoint = create_checkpoint(db, args.organization_id, _read_signing_key(args.private_key))
                _write_checkpoint(args.output, checkpoint)
                message = "Checkpoint created"
            else:
                checkpoint = SignedCheckpoint.model_validate_json(args.checkpoint.read_bytes())
                verify_checkpoint(db, args.organization_id, checkpoint, _read_verification_key(args.public_key))
                message = "Checkpoint verified"
    except CheckpointError as error:
        print(error, file=sys.stderr)
        return 1
    except FileExistsError:
        print("Checkpoint output already exists", file=sys.stderr)
        return 1
    except (ValueError, TypeError, UnsupportedAlgorithm, EOFError):
        print("Invalid checkpoint or signing key", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"Could not access checkpoint or key file ({error.strerror})", file=sys.stderr)
        return 1
    except SQLAlchemyError:
        print("Could not read the audit database", file=sys.stderr)
        return 1

    print(f"{message} for {checkpoint.body.organization_id} through sequence {checkpoint.body.sequence}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
