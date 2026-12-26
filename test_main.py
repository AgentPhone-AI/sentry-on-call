"""Run with: pip install -r requirements.txt pytest && pytest"""

import asyncio
import hashlib
import hmac
import json

import httpx
import pytest

import main

BODY = json.dumps(
    {
        "action": "created",
        "data": {
            "issue": {
                "id": "1",
                "level": "error",
                "title": "boom",
                "project": {"slug": "my-app"},
            }
        },
    }
).encode()
HEADERS = {
    "sentry-hook-resource": "issue",
    "sentry-hook-signature": hmac.new(b"secret", BODY, hashlib.sha256).hexdigest(),
}


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setenv("SENTRY_WEBHOOK_SECRET", "secret")
    monkeypatch.setenv("AGENTPHONE_API_KEY", "key")
    monkeypatch.setenv("AGENTPHONE_AGENT_ID", "agt_1")
    monkeypatch.setenv("ALERT_PHONE_NUMBERS", "+14155550001,+14155550002")
    monkeypatch.delenv("CALL_COOLDOWN_MINUTES", raising=False)
    main.LAST_SENT.clear()


def deliver(times, concurrently):
    async def go():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            posts = [client.post("/sentry", content=BODY, headers=HEADERS) for _ in range(times)]
            if concurrently:
                return await asyncio.gather(*posts)
            return [await post for post in posts]

    return asyncio.run(go())


@pytest.mark.parametrize("concurrently", [True, False])
def test_repeated_deliveries_call_each_number_once(monkeypatch, concurrently):
    called = []

    async def place_call(client, api_key, agent_id, to_number, *rest):
        called.append(to_number)
        await asyncio.sleep(0.05)

    monkeypatch.setattr(main, "place_call", place_call)
    responses = deliver(3, concurrently)

    assert sorted(called) == ["+14155550001", "+14155550002"]
    assert [r.json().get("skipped") for r in responses].count("rate-limited") == 2
    assert len(main.SENDING) == 0  # finished alerts leave no lock behind


@pytest.mark.parametrize("concurrently", [True, False])
def test_next_delivery_tries_again_when_every_call_fails(monkeypatch, concurrently):
    attempts = []

    async def place_call(client, api_key, agent_id, to_number, *rest):
        attempts.append(to_number)
        failing = len(attempts) <= 2
        await asyncio.sleep(0.05)
        if failing:
            raise httpx.ConnectError("down")

    monkeypatch.setattr(main, "place_call", place_call)
    responses = deliver(2, concurrently)

    assert sorted(r.status_code for r in responses) == [200, 502]
    assert len(attempts) == 4
