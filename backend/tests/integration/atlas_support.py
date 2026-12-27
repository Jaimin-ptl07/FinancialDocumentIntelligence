"""Atlas for the correction tests (ADR-0029): `FakeAtlas` in memory, which CI
uses, or `RealAtlas`, a running server named by ATLAS_TEST_ENDPOINT. Both take
the same steps, so the fake cannot quietly drift from the real thing.

    # in a checkout of Atlas; see docs/operations/atlas-corrections.md
    scripts/with-atlas.sh uv run --directory <fdi>/backend pytest \
        tests/integration/extraction/test_corrections_api.py
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime

import httpx
from atlas import Atlas


def _stamp() -> str:
    return datetime.now(UTC).isoformat()


class FakeAtlas:
    """As much of Atlas's HTTP API as a correction uses. `policy` is the
    decision for new actions; `down` makes it unreachable."""

    real = False

    def __init__(self) -> None:
        self.policy = "AWAITING_APPROVAL"
        self.down = False
        self.actions: dict[str, dict] = {}

    def client(self) -> Atlas:
        return Atlas("http://atlas.test", api_key="test", max_retries=0,
                     transport=httpx.MockTransport(self._handle))

    async def state(self, action_id: str) -> str:
        return self.actions[action_id]["state"]

    async def input(self, action_id: str) -> dict:
        return self.actions[action_id]["input"]

    async def decide(self, action_id: str, *, approve: bool, reason: str) -> None:
        action = self.actions[action_id]
        assert action["state"] == "AWAITING_APPROVAL"
        action |= {"state": "AUTHORIZED" if approve else "REJECTED", "state_reason": reason}

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down")
        path = request.url.path.removeprefix("/api/v1")
        body = json.loads(request.content or b"{}")
        if path == "/actions":
            return self._register(body)
        if path == "/reconciliation/lookups":
            return self._look_up()
        if path.endswith("/answers"):
            return self._answer(path.split("/")[3], body)
        action = self.actions[path.split("/")[2]]
        if path.endswith("/claims"):
            if action["state"] != "AUTHORIZED":
                return httpx.Response(409, json={"error": {
                    "code": "ACTION_NOT_CLAIMABLE", "message": "no", "details": {}}})
            action["state"] = "EXECUTING"
            return httpx.Response(201, json={
                "attempt_id": str(uuid.uuid4()), "idempotency_key": action["id"],
                "fencing_token": 1, "lease_seconds": 60})
        if path.endswith("/outcomes"):
            action["state"] = {
                "applied": "SUCCEEDED", "unknown": "OUTCOME_UNKNOWN",
                "not_applied": "NOT_APPLIED" if body.get("retriable") else "FAILED",
            }[body["outcome"]]
            action["state_reason"] = body.get("reason")
            return httpx.Response(200, json={"state": action["state"]})
        assert request.method == "GET", path
        return httpx.Response(200, json=action)

    def _register(self, body: dict) -> httpx.Response:
        for action in self.actions.values():
            if action["operation_key"] == body["operation_key"]:
                if action["input"] != body["input"]:
                    return httpx.Response(409, json={"error": {
                        "code": "OPERATION_KEY_CONFLICT", "message": "no", "details": {}}})
                if action["state"] == "NOT_APPLIED":  # a new attempt needs a new decision
                    action["state"] = self.policy
                return httpx.Response(200, json=action)
        action = body | {
            "id": str(uuid.uuid4()), "agent_id": str(uuid.uuid4()), "input_fingerprint": "v1:x",
            "state": self.policy, "state_reason": "test policy", "version": 1,
            "created_at": _stamp(), "updated_at": _stamp(),
        }
        self.actions[action["id"]] = action
        return httpx.Response(201, json=action)

    def _look_up(self) -> httpx.Response:
        for action in self.actions.values():
            if action["state"] == "OUTCOME_UNKNOWN":
                action["state"] = "RECONCILING"
                return httpx.Response(200, json={"lookup": {
                    "request_id": action["id"], "lookup_number": 1, "lease_seconds": 60,
                    "idempotency_key": action["id"], "action": action}})
        return httpx.Response(200, json={"lookup": None})

    def _answer(self, request_id: str, body: dict) -> httpx.Response:
        state = {"found": "SUCCEEDED", "failed": "OUTCOME_UNKNOWN",
                 "not_found": "NOT_APPLIED"}[body["result"]]
        self.actions[request_id]["state"] = state
        return httpx.Response(200, json={"state": state})


class RealAtlas:
    """The server that scripts/with-atlas.sh of the Atlas repository starts.
    Its policy for `financial_field.update` asks for approval."""

    real = True

    def __init__(self, endpoint: str) -> None:
        self._endpoint = endpoint

    def client(self) -> Atlas:
        return Atlas(self._endpoint, api_key=os.environ["ATLAS_TEST_API_KEY"])

    async def state(self, action_id: str) -> str:
        async with self.client() as atlas:
            return (await atlas.get_action(action_id)).state

    async def input(self, action_id: str) -> dict:
        async with self.client() as atlas:
            return (await atlas.get_action(action_id)).input

    async def decide(self, action_id: str, *, approve: bool, reason: str) -> None:
        async with httpx.AsyncClient(base_url=f"{self._endpoint}/api/v1", timeout=30) as http:
            login = await http.post("/sessions", json={
                "email": os.environ["ATLAS_TEST_OPERATOR_EMAIL"],
                "password": os.environ["ATLAS_TEST_OPERATOR_PASSWORD"]})
            http.headers["Authorization"] = f"Bearer {login.json()['token']}"
            found = await http.get("/approvals", params={"action_id": action_id})
            waiting = next(a for a in found.json()["items"] if a["status"] == "PENDING")
            decided = await http.post(
                f"/approvals/{waiting['id']}/decision",
                json={"decision": "approve" if approve else "reject", "reason": reason})
            decided.raise_for_status()


def make_atlas() -> FakeAtlas | RealAtlas:
    endpoint = os.environ.get("ATLAS_TEST_ENDPOINT")
    return RealAtlas(endpoint) if endpoint else FakeAtlas()
