from datetime import datetime, timedelta, timezone

from app.security import recovery_window_is_active


def test_recovery_window_accepts_expiry_within_fifteen_minutes():
    now = datetime(2026, 12, 27, 20, 0, tzinfo=timezone.utc)
    expiry = (now + timedelta(minutes=10)).isoformat()
    assert recovery_window_is_active(expiry, now=now)


def test_recovery_window_rejects_expired_or_overlong_windows():
    now = datetime(2026, 12, 27, 20, 0, tzinfo=timezone.utc)
    expired = (now - timedelta(seconds=1)).isoformat()
    too_long = (now + timedelta(minutes=16)).isoformat()
    assert not recovery_window_is_active(expired, now=now)
    assert not recovery_window_is_active(too_long, now=now)


def test_recovery_window_requires_timezone_and_valid_timestamp():
    now = datetime(2026, 12, 27, 20, 0, tzinfo=timezone.utc)
    assert not recovery_window_is_active("2026-12-27T20:10:00", now=now)
    assert not recovery_window_is_active("not-a-date", now=now)
    assert not recovery_window_is_active("", now=now)
