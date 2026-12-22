"""Sesiones de presencia: tiempos, reconexiones y datos incompletos."""
from datetime import datetime, timedelta, timezone

from agent.presence_history import analyze_presence


NOW = datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc)


def _event(event_id, event_type, when):
    return {
        "id": event_id, "device_id": 1, "event_type": event_type,
        "detail": None, "timestamp": when.isoformat(),
    }


def test_active_session_and_previous_session_are_calculated():
    first = NOW - timedelta(days=3)
    events = [
        _event(1, "connected", first),
        _event(2, "disconnected", first + timedelta(hours=2)),
        _event(3, "connected", NOW - timedelta(minutes=12)),
    ]
    result = analyze_presence(
        {"first_seen": first.isoformat(), "last_seen": NOW.isoformat()},
        events, online=True, now=NOW,
    )
    assert result["connected_since"] == (NOW - timedelta(minutes=12)).isoformat()
    assert result["current_session_seconds"] == 12 * 60
    assert result["last_session_seconds"] == 2 * 60 * 60
    assert result["connection_count"] == 2
    assert result["connections_24h"] == 1
    assert result["recently_connected"] is True
    assert result["sessions"][0]["active"] is True


def test_duplicate_connected_events_do_not_create_fake_sessions():
    start = NOW - timedelta(hours=4)
    events = [
        _event(1, "connected", start),
        _event(2, "connected", start + timedelta(minutes=2)),
        _event(3, "ip_changed", start + timedelta(minutes=5)),
    ]
    result = analyze_presence(
        {"first_seen": start.isoformat(), "last_seen": NOW.isoformat()},
        events, online=True, now=NOW,
    )
    assert result["connection_count"] == 1
    assert result["current_session_seconds"] == 4 * 60 * 60
    assert result["session_source"] == "event"


def test_missing_events_are_marked_as_inferred():
    first = NOW - timedelta(hours=1)
    result = analyze_presence(
        {"first_seen": first.isoformat(), "last_seen": NOW.isoformat()},
        [], online=True, now=NOW,
    )
    assert result["connected_since"] == first.isoformat()
    assert result["sessions"][0]["inferred"] is True
    assert result["session_source"] == "estimated_first_seen"


def test_offline_device_reports_last_disconnect():
    start = NOW - timedelta(hours=2)
    end = NOW - timedelta(minutes=20)
    result = analyze_presence(
        {"first_seen": start.isoformat(), "last_seen": end.isoformat()},
        [_event(1, "connected", start), _event(2, "disconnected", end)],
        online=False, now=NOW,
    )
    assert result["connected_since"] is None
    assert result["last_disconnected"] == end.isoformat()
    assert result["last_session_seconds"] == 100 * 60
    assert result["sessions"][0]["active"] is False


def test_micro_disconnects_are_merged_using_confirmation_window():
    start = NOW - timedelta(hours=2)
    events = [
        _event(1, "connected", start),
        _event(2, "disconnected", start + timedelta(minutes=30)),
        _event(3, "connected", start + timedelta(minutes=31)),
    ]
    result = analyze_presence(
        {"first_seen": start.isoformat(), "last_seen": NOW.isoformat()},
        events, online=True, now=NOW, disconnection_delay_seconds=120,
    )
    assert result["connection_count"] == 1
    assert result["connected_since"] == start.isoformat()
    assert result["last_disconnected"] is None
    assert result["current_session_seconds"] == 2 * 60 * 60
    assert result["sessions"][0]["inferred"] is True


def test_confirmed_disconnects_remain_separate_sessions():
    start = NOW - timedelta(hours=3)
    events = [
        _event(1, "connected", start),
        _event(2, "disconnected", start + timedelta(minutes=30)),
        _event(3, "connected", start + timedelta(minutes=33)),
    ]
    result = analyze_presence(
        {"first_seen": start.isoformat(), "last_seen": NOW.isoformat()},
        events, online=True, now=NOW, disconnection_delay_seconds=120,
    )
    assert result["connection_count"] == 2
    assert result["last_disconnected"] == (
        start + timedelta(minutes=30)
    ).isoformat()
