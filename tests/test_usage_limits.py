"""
Per-key rate limits, quotas and usage numbers, through the real HTTP routes.
"""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import flamehaven_filesearch.usage_tracker as tracker_module
from flamehaven_filesearch.usage_tracker import (
    QuotaConfig,
    UsageRecord,
    UsageTracker,
    get_usage_tracker,
)

ADMIN = {"Authorization": "Bearer admin_test_key_12345"}


@pytest.fixture
def tracker(tmp_path, monkeypatch):
    tracker = UsageTracker(db_path=str(tmp_path / "usage.db"))
    monkeypatch.setattr(tracker_module, "_usage_tracker", tracker)
    return tracker


@pytest.fixture
def make_key(client, tracker):
    def make(**fields):
        resp = client.post(
            "/api/admin/keys", json={"name": "k", **fields}, headers=ADMIN
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        return body["id"], {"Authorization": f"Bearer {body['key']}"}

    return make


def _record(key_id, status_code=200, **kw):
    return UsageRecord(key_id, "/api/search", status_code=status_code, **kw)


class TestKeyRateLimit:
    def test_key_is_stopped_at_its_own_limit(self, client, make_key):
        _, limited = make_key(rate_limit_per_minute=2)
        _, other = make_key()

        codes = [
            client.get("/api/stores", headers=limited).status_code for _ in range(3)
        ]

        assert codes == [200, 200, 429]
        assert client.get("/api/stores", headers=other).status_code == 200

    def test_answer_says_when_to_try_again(self, client, make_key):
        _, limited = make_key(rate_limit_per_minute=1)
        client.get("/api/stores", headers=limited)
        resp = client.get("/api/stores", headers=limited)
        assert resp.status_code == 429
        assert 1 <= int(resp.headers["Retry-After"]) <= 60

    def test_limit_must_be_positive(self, client, tracker):
        resp = client.post(
            "/api/admin/keys",
            json={"name": "k", "rate_limit_per_minute": 0},
            headers=ADMIN,
        )
        assert resp.status_code == 422


class TestQuota:
    def test_requests_are_recorded(self, client, make_key, tracker):
        key_id, headers = make_key()
        client.get("/api/stores", headers=headers)
        stats = tracker.get_usage_stats(key_id)
        assert stats.total_requests == 1
        assert stats.top_endpoints == [("/api/stores", 1)]

    def test_quota_set_by_admin_stops_the_key(self, client, make_key):
        key_id, headers = make_key()
        resp = client.post(
            f"/api/admin/usage/quota/{key_id}",
            json={"daily_requests": 2},
            headers=ADMIN,
        )
        assert resp.status_code == 200
        codes = [
            client.get("/api/stores", headers=headers).status_code for _ in range(3)
        ]
        assert codes == [200, 200, 429]
        status = client.get(f"/api/admin/usage/quota/{key_id}", headers=ADMIN).json()
        assert status["exceeded"] is True
        assert status["enforced"] is True

    def test_global_quota_stops_every_key(self, client, make_key):
        _, first = make_key()
        _, second = make_key()
        client.post(
            "/api/admin/usage/quota/global", json={"daily_requests": 1}, headers=ADMIN
        )
        assert client.get("/api/stores", headers=first).status_code == 200
        assert client.get("/api/stores", headers=second).status_code == 429

    def test_without_a_quota_nothing_is_refused(self, client, make_key, tracker):
        key_id, headers = make_key()
        tracker.record_usage(_record(key_id, request_tokens=50_000_000))
        assert client.get("/api/stores", headers=headers).status_code == 200
        status = client.get(f"/api/admin/usage/quota/{key_id}", headers=ADMIN).json()
        assert status["enforced"] is False

    def test_switched_off_tracking_also_switches_off_quotas(
        self, client, make_key, tracker, monkeypatch
    ):
        key_id, headers = make_key()
        tracker.set_quota(key_id, QuotaConfig(daily_requests=0))
        assert client.get("/api/stores", headers=headers).status_code == 429
        monkeypatch.setenv("USAGE_TRACKING_ENABLED", "false")
        assert client.get("/api/stores", headers=headers).status_code == 200


class TestUsageNumbers:
    def test_admin_usage_counts_real_requests(self, client, make_key):
        key_id, headers = make_key()
        client.get("/api/stores", headers=headers)
        client.get("/api/stores", headers=headers)
        usage = client.get("/api/admin/usage", headers=ADMIN).json()
        assert usage["total_requests"] == 2
        assert usage["by_endpoint"] == {"/api/stores": 2}
        assert usage["by_key"] == {key_id: 2}

    def test_all_failures_is_zero_percent(self, tracker):
        tracker.record_usage(_record("k", status_code=500))
        assert tracker.get_usage_stats("k").success_rate == 0.0

    def test_same_alert_only_once_an_hour(self, tracker):
        tracker.set_quota("k", QuotaConfig(daily_requests=4, alert_threshold_pct=50))
        for _ in range(4):
            tracker.record_usage(_record("k"))
        alerts = tracker.get_recent_alerts("k", hours=1)
        assert [a["alert_type"] for a in alerts] == ["daily_requests"]

    def test_only_this_month_and_day_count(self, tracker):
        tracker.set_quota("k", QuotaConfig(daily_requests=5))
        old = datetime.now(timezone.utc) - timedelta(days=40)
        tracker.record_usage(_record("k", timestamp=old))
        tracker.record_usage(_record("k", request_tokens=7))
        status = tracker.check_quota_exceeded("k")
        assert status["daily"]["requests"]["current"] == 1
        assert status["monthly"]["requests"]["current"] == 1
        assert status["monthly"]["tokens"]["current"] == 7


def test_tracker_is_the_one_the_routes_use(tracker):
    assert get_usage_tracker() is tracker
    with sqlite3.connect(tracker.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM usage_records").fetchone() == (0,)
