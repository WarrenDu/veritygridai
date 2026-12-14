"""Standalone loopback service for exercising refund submission and recovery."""

import argparse
import sqlite3
from contextlib import closing, contextmanager
from decimal import Decimal
from pathlib import Path
from secrets import compare_digest
from uuid import UUID, uuid4

import uvicorn
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .sandbox_adapter import SANDBOX_PORT, SandboxReceipt, SandboxRefund, sandbox_token


@contextmanager
def _database(path: Path, expected_ledger: str | None = None):
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        if expected_ledger is not None:
            # A file replacement must not redirect an outstanding replay.
            row = db.execute("SELECT id FROM ledger WHERE singleton = 1").fetchone()
            if row is None or row["id"] != expected_ledger:
                raise HTTPException(503, "Sandbox ledger changed")
        yield db


def create_sandbox(path: Path, token: str) -> FastAPI:
    with _database(path) as db:
        db.execute("CREATE TABLE IF NOT EXISTS ledger (singleton INTEGER PRIMARY KEY, id TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO ledger VALUES (1, ?)", (str(uuid4()),))
        ledger = db.execute("SELECT id FROM ledger WHERE singleton = 1").fetchone()["id"]
        db.execute(
            "CREATE TABLE IF NOT EXISTS refunds ("
            "operation_id TEXT PRIMARY KEY, organization_id TEXT NOT NULL, order_id TEXT NOT NULL, "
            "amount TEXT NOT NULL, status TEXT NOT NULL)"
        )

    def authorize(ledger_id: UUID, auth: HTTPAuthorizationCredentials = Depends(HTTPBearer())):
        if not compare_digest(auth.credentials.encode(), token.encode()):
            raise HTTPException(401, "Invalid sandbox credential")
        if str(ledger_id) != ledger:
            raise HTTPException(404, "Unknown ledger")

    app = FastAPI(dependencies=[Depends(authorize)])
    app.state.ledger_id = ledger
    route = "/ledgers/{ledger_id}/refunds/{operation_id}"

    def receipt(db: sqlite3.Connection, operation_id: UUID, organization_id: str) -> SandboxReceipt:
        row = db.execute(
            "SELECT * FROM refunds WHERE operation_id = ? AND organization_id = ?",
            (str(operation_id), organization_id),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Unknown refund")
        return SandboxReceipt(ledger_id=ledger, **row)

    @app.put(route)
    def submit(operation_id: UUID, refund: SandboxRefund) -> SandboxReceipt:
        if Decimal(refund.amount) <= 0:
            raise HTTPException(422, "Refund amount must be positive")
        # The insert is the entire simulated effect. A retry reads the original
        # terminal receipt in the same transaction, even after a process restart.
        status = "FAILED" if refund.order_id == "ORDER-2000" else "SUCCEEDED"
        with _database(path, ledger) as db:
            db.execute(
                "INSERT INTO refunds (operation_id, organization_id, order_id, amount, status) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(operation_id) DO NOTHING",
                (str(operation_id), refund.organization_id, refund.order_id, refund.amount, status),
            )
            result = receipt(db, operation_id, refund.organization_id)
            if result.order_id != refund.order_id or result.amount != refund.amount:
                raise HTTPException(409, "Operation already bound to another refund")
            return result

    @app.get(route)
    def lookup(operation_id: UUID, organization_id: str) -> SandboxReceipt:
        with _database(path, ledger) as db:
            return receipt(db, operation_id, organization_id)

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("refund-sandbox.db"))
    args = parser.parse_args()
    application = create_sandbox(args.database, sandbox_token())
    print(f"VERITYGRID_SANDBOX_LEDGER_ID={application.state.ledger_id}", flush=True)
    uvicorn.run(application, host="127.0.0.1", port=SANDBOX_PORT)
