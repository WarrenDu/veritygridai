"""Forward signed sandbox events and verify a delayed one-cent failure."""

from contextlib import contextmanager
import os
from pathlib import Path
from queue import Queue, Empty
import re
import subprocess
import sys
from threading import Thread
import time

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from .downstream import DownstreamUnavailable
from .models import StripeTestEvent
from .process_stripe_events import process_event
from .stripe_sandbox_check import prepare_payment

URL = "http://127.0.0.1:18426/api/v1/webhooks/stripe-test"


@contextmanager
def child(args, env, **kwargs):
    proc = subprocess.Popen(args, env=env, **kwargs)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait()


def signing_secret(listener):
    secrets = Queue()

    def read():
        for line in listener.stdout:
            match = re.search(rb"whsec_[a-zA-Z0-9]{16,}", line)
            if match:
                secrets.put(match.group().decode())
        secrets.put(None)

    Thread(target=read, daemon=True).start()
    try:
        secret = secrets.get(timeout=40)
    except Empty:
        secret = None
    if not secret:
        raise ValueError("Stripe listener did not become ready. Check CLI access and network.")
    return secret


def verify(adapter, data, save, engine, listener, server):
    for _ in range(60):
        if server.poll() is not None or listener.poll() is not None:
            raise ValueError("Listener or receiver stopped. Check local port 18426.")
        try:
            if httpx.post(URL, content=b"", trust_env=False, timeout=1).status_code == 400:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    else:
        raise ValueError("Local receiver did not become ready.")
    print("Stripe listener and local receiver ready.", flush=True)
    if "attempted" not in data:
        data["attempted"] = int(time.time())
        save()
        data["receipt"] = adapter.submit_failure_probe()
        save()
        print("One-cent refund initially succeeded.", flush=True)
    print("Waiting up to 10 minutes for signed refund.failed and provider confirmation.", flush=True)
    for _ in range(120):
        with Session(engine) as db:
            event = db.scalar(select(StripeTestEvent).filter_by(
                charge_id=data["charge"], operation_id=adapter.failure_probe_operation,
                event_type="refund.failed", amount_cents=1,
            ))
            if event and event.receipt_id == data.get("receipt", event.receipt_id):
                with Session(engine) as worker:
                    try:
                        result = process_event(worker, event.event_id, adapter)
                    except DownstreamUnavailable:
                        result = "PENDING"
                if result == "PROBE_CONFIRMED":
                    data.update(receipt=event.receipt_id, event=event.event_id, confirmed=int(time.time()))
                    save()
                    print("PROBE_CONFIRMED: signed refund.failed and original Stripe receipt verified.")
                    return
        if listener.poll() is not None or server.poll() is not None:
            raise ValueError("Listener stopped. Check Stripe delivery before retrying.")
        time.sleep(5)
    raise ValueError("No confirmation yet. Inspect Stripe delivery. Do not submit another refund.")


def run():
    if os.getenv("VERITYGRID_OPERATOR_IDENTITIES"):
        raise ValueError("Local sandbox only.")
    cli = Path(os.getenv("STRIPE_CLI_PATH", "stripe"))
    folder = Path.home() / ".veritygrid" / "sandbox"
    key = os.getenv("VERITYGRID_STRIPE_TEST_KEY", "")
    adapter, data, save, _ = prepare_payment(key, folder, failure=True)
    if data.get("confirmed"):
        print("PROBE_CONFIRMED previously. No new refund submitted.")
        return
    database = "sqlite:///" + (folder / "events5126.db").as_posix()
    env = {k: v for k, v in os.environ.items() if "STRIPE" not in k and not k.startswith("VERITYGRID_")}
    args = [str(cli), "listen", "--events", "refund.failed,refund.updated", "--forward-to", URL]
    with child(args, dict(env, STRIPE_API_KEY=key), stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as listener:
        receiver = dict(env, VERITYGRID_DATABASE_URL=database, VERITYGRID_STRIPE_TEST_CHARGE=data["charge"],
                        VERITYGRID_STRIPE_TEST_WEBHOOK_SECRET=signing_secret(listener))
        with child([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                    "--port", "18426", "--log-level", "error"], receiver) as server:
            engine = create_engine(database)
            try:
                verify(adapter, data, save, engine, listener, server)
            finally:
                engine.dispose()


if __name__ == "__main__":
    try:
        run()
    except (OSError, httpx.HTTPError):
        raise SystemExit("Check the Stripe CLI path, local files and network. Inspect Stripe before retrying.") from None
    except (ValueError, DownstreamUnavailable) as error:
        raise SystemExit(str(error)) from None
