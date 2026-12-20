"""Offline tests for streaming late-event replay and arrival-order window recomputation."""
from __future__ import annotations

import datetime as dt

from scripts.verify_lakehouse import _late_signature, batch_recompute
from stream.replay_events import generate


def _ms(ts: str) -> int:
    return int(dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000)


def test_replay_appends_late_events_after_watermark_sentinel():
    rows = generate(events=200, videos=4, minutes=3, seed=1, start="2026-12-17T02:00:00Z",
                    late_events=25, late_seed=9)
    assert len(rows) == 200 + 1 + 25
    sentinel_idx = next(i for i, r in enumerate(rows) if r["video_id"] == "__watermark__")
    assert sentinel_idx == 200
    sentinel_time = rows[sentinel_idx]["event_time"]
    late_rows = rows[sentinel_idx + 1:]
    assert len(late_rows) == 25
    assert all(r["video_id"] != "__watermark__" for r in late_rows)
    base = _ms("2026-12-17T02:00:00Z")
    assert all(base <= r["event_time"] < base + 3 * 60_000 for r in late_rows)
    assert all(r["event_time"] < sentinel_time for r in late_rows)
    # deterministic
    rows2 = generate(events=200, videos=4, minutes=3, seed=1, start="2026-12-17T02:00:00Z",
                     late_events=25, late_seed=9)
    assert rows == rows2


def test_batch_recompute_classifies_late_events_by_arrival_order():
    base = _ms("2026-12-17T02:00:00Z")
    events = [
        {"video_id": "v1", "user_id": "u1", "tab": 0, "event_type": "impression", "event_time": base + 10_000},
        {"video_id": "v1", "user_id": "u2", "tab": 1, "event_type": "click", "event_time": base + 20_000},
        # sentinel advances watermark to 02:01:05
        {"video_id": "__watermark__", "user_id": "system", "tab": 0, "event_type": "heartbeat",
         "event_time": base + 70_000},
        # late: window [02:00, 02:01) already closed
        {"video_id": "v1", "user_id": "u3", "tab": 2, "event_type": "impression", "event_time": base + 30_000},
        # next window event (on time, window [02:01, 02:02) not closed yet)
        {"video_id": "v2", "user_id": "u4", "tab": 0, "event_type": "impression", "event_time": base + 80_000},
    ]
    closed, pending, watermark_ms, late = batch_recompute(events)
    assert watermark_ms == base + 80_000 - 5_000
    key = ("2026-12-17", "2026-12-17 02:00", "v1")
    assert closed[key] == {"impressions": 1, "clicks": 1, "long_views": 0}
    assert len(late) == 1
    assert late[0]["video_id"] == "v1" and late[0]["event_type"] == "impression"
    assert late[0]["event_time"] == base + 30_000
    assert ("2026-12-17", "2026-12-17 02:01", "v2") in pending
    assert _late_signature(late[0]) == ("v1", "u3", 2, "impression", base + 30_000)
