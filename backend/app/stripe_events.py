"""Receive signed Stripe sandbox failures without trusting them as ledger evidence."""

import hmac
import json
import os
import re
import time
from dataclasses import dataclass, field
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from .db import get_db, write_transaction
from .models import StripeTestEvent
from .stripe_test_refunds import StripeRefund


router = APIRouter()
MAX_EVENT_BYTES = 256 * 1024


@dataclass(frozen=True)
class StripeReceiver:
    charge: str
    secret: bytes = field(repr=False)

    def authentic(self, header: str, body: bytes) -> bool:
        timestamps, signatures = [], []
        for part in header.split(","):
            key, _, value = part.strip().partition("=")
            if key == "t":
                timestamps.append(value)
            elif key == "v1" and re.fullmatch(r"[a-f0-9]{64}", value):
                signatures.append(value)
        if len(timestamps) != 1 or not re.fullmatch(r"[0-9]{1,12}", timestamps[0]):
            return False
        timestamp = timestamps[0]
        expected = hmac.digest(self.secret, timestamp.encode("ascii") + b"." + body, "sha256").hex()
        return (any(hmac.compare_digest(expected, signature) for signature in signatures)
                and abs(int(time.time()) - int(timestamp)) <= 300)

    def parse(self, body: bytes) -> dict | None:
        try:
            event = json.loads(body.decode("utf-8"))
            if (not isinstance(event, dict) or event.get("object") != "event" or event.get("livemode") is not False
                    or not isinstance(event.get("id"), str) or not re.fullmatch(r"evt_[a-zA-Z0-9]{1,96}", event["id"])):
                raise ValueError
            if event.get("account") is not None or event.get("context") is not None:
                return None
            if event.get("type") not in ("refund.failed", "refund.updated"):
                return None
            data = event.get("data")
            if not isinstance(data, dict) or not isinstance(data.get("object"), dict):
                raise ValueError
            raw = data["object"]
            if raw.get("charge") != self.charge or raw.get("status") != "failed":
                return None
            refund = StripeRefund.model_validate(raw)
            operation = refund.metadata.get("veritygrid_operation")
            if operation is None:
                return None
            if (str(UUID(operation)) != operation or refund.amount > 99_999_999 or len(refund.id) > 100
                    or raw.get("livemode", False) is not False):
                raise ValueError
        except (ValueError, RecursionError):
            raise HTTPException(400, "Invalid Stripe test event") from None
        return {
            "event_id": event["id"], "event_type": event["type"], "charge_id": self.charge,
            "receipt_id": refund.id, "operation_id": operation, "amount_cents": refund.amount,
        }


def configured_receiver() -> StripeReceiver | None:
    secret = os.getenv("VERITYGRID_STRIPE_TEST_WEBHOOK_SECRET")
    if secret is None:
        return None
    if os.getenv("VERITYGRID_OPERATOR_IDENTITIES"):
        raise ValueError("Stripe test webhooks require local demo mode")
    if not re.fullmatch(r"whsec_[A-Za-z0-9]{16,}", secret):
        raise ValueError("Expected a Stripe test webhook signing secret")
    charge = os.getenv("VERITYGRID_STRIPE_TEST_CHARGE", "")
    if not re.fullmatch(r"ch_[a-zA-Z0-9]{1,80}", charge):
        raise ValueError("Expected a dedicated Stripe test charge")
    return StripeReceiver(charge, secret.encode("ascii"))


async def verified_event(request: Request) -> dict | None:
    receiver = getattr(request.app.state, "stripe_receiver", None)
    if receiver is None:
        raise HTTPException(404, "Stripe test receiver disabled")
    headers = request.headers.getlist("stripe-signature")
    if len(headers) != 1:
        raise HTTPException(400, "Invalid Stripe signature")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_EVENT_BYTES:
            raise HTTPException(413, "Stripe test event too large")
        body.extend(chunk)
    raw = bytes(body)
    if not receiver.authentic(headers[0], raw):
        raise HTTPException(400, "Invalid Stripe signature")
    return receiver.parse(raw)


@router.post("/api/v1/webhooks/stripe-test", status_code=204)
def receive_event(event: dict | None = Depends(verified_event), db: Session = Depends(get_db)) -> Response:
    if event is not None:
        # Concurrent redeliveries share the same serialized check and insert.
        with write_transaction(db):
            prior = db.get(StripeTestEvent, event["event_id"])
            if prior is None:
                db.add(StripeTestEvent(**event))
            elif any(getattr(prior, key) != value for key, value in event.items()):
                raise HTTPException(409, "Conflicting Stripe test event ID")
    return Response(status_code=204)
