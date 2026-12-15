import os
import sys

from fastapi.testclient import TestClient

# Fix path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from app import main


def _payload():
    return {
        "action": "opened",
        "installation": {"id": 110675173},
        "repository": {"clone_url": "https://github.com/example/repo.git"},
        "pull_request": {
            "number": 23,
            "head": {"sha": "abc1234def5678"},
            "base": {"ref": "main"},
        },
    }


def _post(client, delivery_id="delivery-1", payload=None, signature="sha256=ok"):
    headers = {"X-Hub-Signature-256": signature}
    if delivery_id is not None:
        headers["X-GitHub-Delivery"] = delivery_id
    return client.post("/webhook", json=payload or _payload(), headers=headers)


def _patch_base(monkeypatch):
    monkeypatch.setattr(main, "verify_signature", lambda payload, sig: True)


def test_valid_delivery_enqueues_once(monkeypatch):
    _patch_base(monkeypatch)
    calls = []

    async def claim_true(*a, **k):
        return True

    async def noop(*a, **k):
        return None

    monkeypatch.setattr(main, "claim_delivery", claim_true)
    monkeypatch.setattr(main, "mark_enqueued", noop)
    monkeypatch.setattr(main, "release_delivery", noop)
    monkeypatch.setattr(main.review_pr, "delay", lambda *a: calls.append(a))

    client = TestClient(main.app)
    res = _post(client, delivery_id="delivery-1")

    assert res.status_code == 202
    assert res.json()["status"] == "accepted"
    assert res.json()["delivery_id"] == "delivery-1"
    assert calls == [
        (
            "https://github.com/example/repo.git",
            "abc1234def5678",
            23,
            110675173,
            "main",
        )
    ]


def test_duplicate_delivery_not_enqueued(monkeypatch):
    _patch_base(monkeypatch)
    calls = []

    async def claim_false(*a, **k):
        return False

    async def noop(*a, **k):
        return None

    monkeypatch.setattr(main, "claim_delivery", claim_false)
    monkeypatch.setattr(main, "mark_enqueued", noop)
    monkeypatch.setattr(main, "release_delivery", noop)
    monkeypatch.setattr(main.review_pr, "delay", lambda *a: calls.append(a))

    client = TestClient(main.app)
    res = _post(client, delivery_id="delivery-dup")

    assert res.status_code == 200
    assert res.json() == {"status": "duplicate", "delivery_id": "delivery-dup"}
    assert calls == []


def test_missing_delivery_id_returns_400(monkeypatch):
    _patch_base(monkeypatch)
    calls = []

    async def claim_true(*a, **k):
        return True

    monkeypatch.setattr(main, "claim_delivery", claim_true)
    monkeypatch.setattr(main.review_pr, "delay", lambda *a: calls.append(a))

    client = TestClient(main.app)
    res = _post(client, delivery_id=None)

    assert res.status_code == 400
    assert res.json()["reason"] == "Missing X-GitHub-Delivery"
    assert calls == []


def test_invalid_signature_returns_401_without_claim(monkeypatch):
    monkeypatch.setattr(main, "verify_signature", lambda payload, sig: False)
    calls = []

    async def claim_true(*a, **k):
        calls.append("claimed")
        return True

    monkeypatch.setattr(main, "claim_delivery", claim_true)
    monkeypatch.setattr(main.review_pr, "delay", lambda *a: calls.append("enqueued"))

    client = TestClient(main.app)
    res = _post(client, delivery_id="delivery-bad-sig")

    assert res.status_code == 401
    assert calls == []


def test_ignored_action_does_not_claim_or_enqueue(monkeypatch):
    _patch_base(monkeypatch)
    calls = []

    async def claim_true(*a, **k):
        calls.append("claimed")
        return True

    monkeypatch.setattr(main, "claim_delivery", claim_true)
    monkeypatch.setattr(main.review_pr, "delay", lambda *a: calls.append("enqueued"))

    payload = _payload()
    payload["action"] = "closed"

    client = TestClient(main.app)
    res = _post(client, delivery_id="delivery-ignored", payload=payload)

    assert res.status_code == 200
    assert res.json()["reason"] == "Action 'closed' not supported"
    assert calls == []


def test_enqueue_failure_releases_claim(monkeypatch):
    _patch_base(monkeypatch)
    events = []

    async def claim_true(*a, **k):
        return True

    async def release(*a, **k):
        events.append("released")

    async def noop(*a, **k):
        return None

    def boom(*a, **k):
        raise RuntimeError("broker down")

    monkeypatch.setattr(main, "claim_delivery", claim_true)
    monkeypatch.setattr(main, "release_delivery", release)
    monkeypatch.setattr(main, "mark_enqueued", noop)
    monkeypatch.setattr(main.review_pr, "delay", boom)

    client = TestClient(main.app)
    res = _post(client, delivery_id="delivery-enqueue-fail")

    assert res.status_code == 503
    assert res.json()["reason"] == "Could not enqueue review job"
    assert events == ["released"]


def test_idempotency_error_returns_503(monkeypatch):
    _patch_base(monkeypatch)
    calls = []

    async def claim_boom(*a, **k):
        raise RuntimeError("redis down")

    monkeypatch.setattr(main, "claim_delivery", claim_boom)
    monkeypatch.setattr(main.review_pr, "delay", lambda *a: calls.append(a))

    client = TestClient(main.app)
    res = _post(client, delivery_id="delivery-redis-down")

    assert res.status_code == 503
    assert res.json()["reason"] == "Idempotency check failed"
    assert calls == []
