"""Unit tests for persistent JSON storage, backup recovery, and state merging."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.config import Internship
from src.storage import BotState, StateStorage, StorageCorruptionError, merge_states


def _make_internship(item_id: str, slug: str, title: str = "Python Intern") -> Internship:
    return Internship(
        id=item_id,
        slug=slug,
        title=title,
        company="Test Corp",
        url=f"https://vtu.internyet.in/internships/{slug}",
        duration="3 month",
        deadline="2026-12-31",
        internship_type="Free",
        work_mode="Remote",
        description="Remote Python role",
    )


def test_storage_round_trip_and_duplicate_checks(tmp_path: Path):
    db_path = tmp_path / "internships.json"
    storage = StateStorage(db_path)

    initial = storage.load()
    assert initial.initialized is False
    assert initial.seen_internships == {}

    item = _make_internship("21888", "13425-python-intern")
    initial.initialized = True
    initial.record_internship(item, seen_at="2026-12-23T00:00:00+00:00")
    storage.save(initial)

    reloaded = storage.load()
    assert reloaded.initialized is True
    assert reloaded.is_seen(item) is True

    # Same URL with trailing slash and different ID should still match by canonical URL.
    same_url_diff_id = Internship(
        id="99999",
        slug="13425-python-intern",
        title="Python Intern",
        company="Test Corp",
        url="https://vtu.internyet.in/internships/13425-python-intern/",
        duration="3 month",
        deadline="2026-12-31",
        internship_type="Free",
        work_mode="Remote",
    )
    assert reloaded.is_seen(same_url_diff_id) is True

    brand_new = _make_internship("21999", "99999-go-intern", title="Go Intern")
    assert reloaded.is_seen(brand_new) is False


def test_storage_recovers_from_backup_when_primary_corrupted(tmp_path: Path):
    db_path = tmp_path / "internships.json"
    storage = StateStorage(db_path)

    # First save creates primary; second save creates .bak of first valid state.
    state1 = BotState(initialized=True)
    state1.record_internship(_make_internship("1", "1-first"))
    storage.save(state1)

    state2 = storage.load()
    state2.record_internship(_make_internship("2", "2-second"))
    storage.save(state2)

    # Corrupt primary file.
    db_path.write_text("{corrupted json!!!", encoding="utf-8")

    recovered = storage.load()
    assert recovered.initialized is True
    assert "1" in recovered.seen_internships


def test_storage_raises_when_corrupted_without_backup(tmp_path: Path):
    db_path = tmp_path / "internships.json"
    db_path.write_text("not valid json", encoding="utf-8")

    storage = StateStorage(db_path)
    with pytest.raises(StorageCorruptionError):
        storage.load()


def test_merge_states_preserves_history_and_deduplicates_pending():
    item1 = _make_internship("101", "101-role-a")
    item2 = _make_internship("102", "102-role-b")
    item3 = _make_internship("103", "103-role-c")

    remote = BotState(initialized=True, last_scan_status="success")
    remote.record_internship(item1, seen_at="2026-12-23T01:00:00+00:00", notified_at="2026-12-23T01:00:05+00:00")
    remote.record_internship(item2, seen_at="2026-12-23T01:10:00+00:00", notified_at=None)
    remote.enqueue_pending([item2])

    local = BotState(initialized=True, last_scan_status="pending_notification")
    local.record_internship(item1, seen_at="2026-12-23T01:05:00+00:00", notified_at=None)
    local.record_internship(item3, seen_at="2026-12-23T01:20:00+00:00", notified_at=None)
    local.enqueue_pending([item1, item3])

    merged = merge_states(remote, local)
    assert set(merged.seen_internships.keys()) == {"101", "102", "103"}
    # Earliest first_seen_at and existing notified_at for item1 should be preserved.
    assert merged.seen_internships["101"]["first_seen_at"] == "2026-12-23T01:00:00+00:00"
    assert merged.seen_internships["101"]["notified_at"] == "2026-12-23T01:00:05+00:00"

    # item1 is already notified, so only item2 and item3 remain pending.
    pending_ids = {item["id"] for item in merged.pending_notifications}
    assert pending_ids == {"102", "103"}
