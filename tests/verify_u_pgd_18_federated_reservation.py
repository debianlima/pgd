#!/usr/bin/env python3
"""Verificador PGD-N01 — reserva federada e fencing (DEV).

Simulador determinístico de lease/fencing. Não é runtime, scheduler ou broker;
prova contrato, concorrência, expiração, revogação e fencing antigo.
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "contratos/pgd-1.0/federated-reservation.schema.json"
EVIDENCE_PATH = ROOT / "dados/pgd-1.0/U-PGD-18-federated-reservation.yaml"


def now() -> datetime:
    return datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def token(resource: str, epoch: int, requester: str, at: datetime) -> str:
    raw = f"{resource}:{epoch}:{requester}:{iso(at)}".encode()
    return hashlib.sha256(raw).hexdigest()[:32]


class ReservationBook:
    def __init__(self) -> None:
        self.by_resource: dict[str, dict[str, Any]] = {}
        self.by_id: dict[str, dict[str, Any]] = {}
        self.by_idem: dict[tuple[str, str, str], str] = {}

    def acquire(self, resource: str, requester: str, authorization_ref: str,
                at: datetime, ttl_seconds: int = 60, idem: str | None = None) -> dict[str, Any]:
        if not authorization_ref:
            return {"status": "DENIED_AUTH"}
        key = (idem, resource, requester) if idem else None
        if key and key in self.by_idem:
            return {"status": "IDEMPOTENT", "reservation_id": self.by_idem[key]}
        if idem and any(k[0] == idem for k in self.by_idem):
            return {"status": "IDEMPOTENCY_MISMATCH"}
        current = self.by_resource.get(resource)
        if current and current["status"] == "RESERVED":
            expires = datetime.fromisoformat(current["lease"]["expires_at"].replace("Z", "+00:00"))
            if at < expires:
                return {"status": "CONFLICT", "reservation_id": current["reservation_id"]}
            current["status"] = "EXPIRED"
            current["updated_at"] = iso(at)
        epoch = 1 if not current else current["lease"]["epoch"] + 1
        rid = f"reservation://{resource}/{epoch}"
        body = {
            "schema_version": "pgd-federated-reservation/1",
            "reservation_id": rid,
            "project_ref": "project-a",
            "resource_ref": resource,
            "provider_ref": "provider://federated",
            "requester": requester,
            "authorization_ref": authorization_ref,
            "status": "RESERVED",
            "lease": {"lease_id": f"lease://{resource}/{epoch}", "epoch": epoch,
                      "expires_at": iso(at + timedelta(seconds=ttl_seconds)),
                      "revoked_at": None},
            "fence": {"token": token(resource, epoch, requester, at), "epoch": epoch},
            "capacity": {"units": 1, "exclusive": True},
            "created_at": iso(at),
            "updated_at": iso(at),
            "idempotency_key": idem or f"idem://{resource}/{epoch}",
            "authority_effect": "NONE",
        }
        self.by_resource[resource] = body
        self.by_id[rid] = body
        if key:
            self.by_idem[key] = rid
        return {"status": "RESERVED", "reservation_id": rid, "fence": body["fence"]}

    def release(self, reservation_id: str, fence_token: str, at: datetime) -> dict[str, Any]:
        res = self.by_id.get(reservation_id)
        if not res:
            return {"status": "NOT_FOUND"}
        if res["status"] == "REVOKED":
            return {"status": "REVOKED"}
        if res["status"] != "RESERVED":
            return {"status": "NOT_ACTIVE"}
        if fence_token != res["fence"]["token"]:
            return {"status": "FENCED"}
        expires = datetime.fromisoformat(res["lease"]["expires_at"].replace("Z", "+00:00"))
        if at >= expires:
            res["status"] = "EXPIRED"
            res["updated_at"] = iso(at)
            return {"status": "EXPIRED"}
        res["status"] = "RELEASED"
        res["updated_at"] = iso(at)
        return {"status": "RELEASED"}

    def revoke(self, reservation_id: str, at: datetime) -> dict[str, Any]:
        res = self.by_id.get(reservation_id)
        if not res:
            return {"status": "NOT_FOUND"}
        res["status"] = "REVOKED"
        res["lease"]["revoked_at"] = iso(at)
        res["updated_at"] = iso(at)
        return {"status": "REVOKED"}


def validate(payload: dict[str, Any], schema: dict[str, Any]) -> None:
    jsonschema.validate(payload, schema, format_checker=jsonschema.FormatChecker())


def main() -> int:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    book = ReservationBook()
    at = now()
    first = book.acquire("gpu://a100/0", "worker-1", "grant://g1", at, idem="idem-1")
    assert first["status"] == "RESERVED"
    assert book.acquire("gpu://a100/0", "worker-2", "grant://g2", at)["status"] == "CONFLICT"
    assert book.acquire("gpu://a100/0", "worker-1", "grant://g1", at, idem="idem-1")["status"] == "IDEMPOTENT"
    assert book.acquire("gpu://a100/0", "worker-3", "", at)["status"] == "DENIED_AUTH"
    other = ReservationBook()
    assert other.acquire("gpu://b/0", "w1", "grant://g1", at, idem="shared")["status"] == "RESERVED"
    assert other.acquire("gpu://c/0", "w2", "grant://g2", at, idem="shared")["status"] == "IDEMPOTENCY_MISMATCH"
    assert "gpu://c/0" not in other.by_resource

    rid = first["reservation_id"]
    assert book.release(rid, "0" * 32, at)["status"] == "FENCED"
    assert book.release(rid, first["fence"]["token"], at)["status"] == "RELEASED"

    expire_book = ReservationBook()
    exp = expire_book.acquire("gpu://expire/0", "worker-9", "grant://g9", at)
    assert exp["status"] == "RESERVED"
    exp2 = expire_book.acquire("gpu://expire/0", "worker-10", "grant://g10", at + timedelta(seconds=61))
    assert exp2["status"] == "RESERVED" and exp2["fence"]["epoch"] == 2
    assert expire_book.by_id[exp["reservation_id"]]["status"] == "EXPIRED"

    at2 = at + timedelta(seconds=61)
    old = book.by_id[rid]
    old_fence = old["fence"]["token"]
    second = book.acquire("gpu://a100/0", "worker-2", "grant://g2", at2)
    assert second["status"] == "RESERVED"
    assert second["fence"]["epoch"] == 2
    assert book.release(second["reservation_id"], old_fence, at2)["status"] == "FENCED"
    assert book.revoke(second["reservation_id"], at2)["status"] == "REVOKED"
    assert book.release(second["reservation_id"], second["fence"]["token"], at2)["status"] == "REVOKED"
    third = book.acquire("gpu://a100/0", "worker-4", "grant://g4", at2)
    assert third["status"] == "RESERVED" and third["fence"]["epoch"] == 3

    for sample in book.by_id.values():
        validate(copy.deepcopy(sample), schema)
    revoked = copy.deepcopy(book.by_id[second["reservation_id"]])
    validate(revoked, schema)

    invalid_cases = []
    x = copy.deepcopy(first and book.by_id[first["reservation_id"]]); x.pop("authorization_ref"); invalid_cases.append((x, "missing-authorization"))
    x = copy.deepcopy(book.by_id[first["reservation_id"]]); x["authority_effect"] = "EXPAND"; invalid_cases.append((x, "authority-growth"))
    x = copy.deepcopy(book.by_id[first["reservation_id"]]); x["fence"]["token"] = "short"; invalid_cases.append((x, "short-fence"))
    x = copy.deepcopy(book.by_id[first["reservation_id"]]); x["lease"]["epoch"] = 0; invalid_cases.append((x, "zero-epoch"))
    for payload, label in invalid_cases:
        try:
            validate(payload, schema)
        except jsonschema.ValidationError:
            continue
        raise AssertionError("expected invalid: " + label)

    evidence = yaml.safe_load(EVIDENCE_PATH.read_text(encoding="utf-8"))
    validate(evidence["sample_reserved"], schema)
    validate(evidence["sample_revoked"], schema)
    assert evidence["boundary"]["lease_owner"] == "PGD"
    assert evidence["boundary"]["rhgd_role"] == "transport_only"
    assert evidence["boundary"]["no_duplicate_reservation"] is True
    docs = (ROOT / "docs/U-PGD-18-federated-reservation-fencing.md").read_text(encoding="utf-8")
    assert "lease" in docs and "fencing" in docs and "PGD" in docs
    print("PGD_N01_FEDERATED_RESERVATION=PASS")
    print("CONCURRENCY_NO_DOUBLE_RESERVATION=PASS")
    print("LEASE_EXPIRY_AND_FENCE=PASS")
    print("REVOKED_AND_OLD_FENCE=PASS")
    print("AUTHORITY_EFFECT=NONE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
