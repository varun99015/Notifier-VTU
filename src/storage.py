"""Persistent JSON storage with corruption protection and concurrent state merging."""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.config import Internship, normalize_url

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1


class StorageCorruptionError(RuntimeError):
    """Raised when the persistent state file and its backup are corrupted."""


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


@dataclass
class BotState:
    """In-memory representation of the persistent bot database."""

    schema_version: int = SCHEMA_VERSION
    initialized: bool = False
    last_updated: str = ""
    last_scan_status: str = "never"
    seen_internships: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending_notifications: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize state into a JSON-compatible dictionary."""
        return {
            "schema_version": self.schema_version,
            "initialized": self.initialized,
            "last_updated": self.last_updated or utc_now_iso(),
            "last_scan_status": self.last_scan_status,
            "seen_internships": self.seen_internships,
            "pending_notifications": self.pending_notifications,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BotState:
        """Validate and deserialize raw JSON dictionary into BotState."""
        if not isinstance(raw, dict):
            raise StorageCorruptionError("State root JSON must be an object.")

        seen = raw.get("seen_internships", {})
        pending = raw.get("pending_notifications", [])
        if not isinstance(seen, dict) or not isinstance(pending, list):
            raise StorageCorruptionError(
                "Invalid types for 'seen_internships' or 'pending_notifications'."
            )

        return cls(
            schema_version=int(raw.get("schema_version", SCHEMA_VERSION)),
            initialized=bool(raw.get("initialized", False)),
            last_updated=str(raw.get("last_updated", "")),
            last_scan_status=str(raw.get("last_scan_status", "never")),
            seen_internships=seen,
            pending_notifications=[item for item in pending if isinstance(item, dict)],
        )

    def seen_lookup_sets(self) -> tuple[set[str], set[str]]:
        """Build fast lookup sets for seen internship IDs and canonical URLs."""
        seen_ids: set[str] = set()
        seen_urls: set[str] = set()

        for key, record in self.seen_internships.items():
            if key:
                seen_ids.add(str(key).strip())
            if isinstance(record, dict):
                rec_id = str(record.get("id", "")).strip()
                if rec_id:
                    seen_ids.add(rec_id)
                rec_slug = str(record.get("slug", "")).strip()
                if rec_slug:
                    seen_ids.add(rec_slug)
                rec_url = normalize_url(str(record.get("url", "")))
                if rec_url:
                    seen_urls.add(rec_url)

        return seen_ids, seen_urls

    def find_seen_record(
        self, internship: Internship
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Return (key, record) for a previously stored internship matching ID, slug, or URL."""
        candidate_keys = [k for k in (internship.unique_key, internship.id, internship.slug) if k]
        for cand in candidate_keys:
            if cand in self.seen_internships and isinstance(self.seen_internships[cand], dict):
                return cand, self.seen_internships[cand]

        target_url = internship.canonical_url
        for key, record in self.seen_internships.items():
            if not isinstance(record, dict):
                continue
            rec_id = str(record.get("id", "")).strip()
            rec_slug = str(record.get("slug", "")).strip()
            if (internship.id and rec_id == internship.id) or (
                internship.slug and rec_slug == internship.slug
            ):
                return key, record
            if target_url and normalize_url(str(record.get("url", ""))) == target_url:
                return key, record

        return None, None

    def is_seen(self, internship: Internship) -> bool:
        """Return True if an internship matches any previously stored ID or URL."""
        _, record = self.find_seen_record(internship)
        return record is not None

    def record_internship(
        self,
        internship: Internship,
        *,
        seen_at: str | None = None,
        notified_at: str | None = None,
        baseline: bool = False,
        storage_key: str | None = None,
    ) -> str:
        """Insert or update an internship record in seen_internships."""
        key = storage_key or internship.unique_key
        existing = self.seen_internships.get(key, {})
        payload = internship.to_dict()
        payload.pop("alert_reason", None)
        payload["first_seen_at"] = existing.get("first_seen_at") or seen_at or utc_now_iso()
        payload["notified_at"] = notified_at if notified_at is not None else existing.get("notified_at")
        payload["baseline"] = bool(existing.get("baseline", baseline))
        self.seen_internships[key] = payload
        return key

    def enqueue_pending(self, internships: list[Internship]) -> int:
        """Add internships to pending_notifications without duplicating queued entries."""
        existing_ids = {
            str(item.get("id", "")).strip()
            for item in self.pending_notifications
            if item.get("id")
        }
        existing_urls = {
            normalize_url(str(item.get("url", "")))
            for item in self.pending_notifications
            if item.get("url")
        }

        added = 0
        for internship in internships:
            if internship.unique_key in existing_ids or (
                internship.canonical_url and internship.canonical_url in existing_urls
            ):
                continue
            self.pending_notifications.append(internship.to_dict())
            existing_ids.add(internship.unique_key)
            if internship.canonical_url:
                existing_urls.add(internship.canonical_url)
            added += 1
        return added

    def get_pending_internships(self) -> list[Internship]:
        """Return Internship models for all queued pending notifications."""
        return [Internship.from_dict(item) for item in self.pending_notifications]

    def mark_pending_delivered(self, delivered: list[Internship], delivered_at: str | None = None) -> None:
        """Clear delivered notifications and stamp notified_at on seen records."""
        timestamp = delivered_at or utc_now_iso()
        delivered_keys = {item.unique_key for item in delivered}
        delivered_urls = {item.canonical_url for item in delivered if item.canonical_url}

        for key, record in self.seen_internships.items():
            rec_url = normalize_url(str(record.get("url", "")))
            if key in delivered_keys or (rec_url and rec_url in delivered_urls):
                record["notified_at"] = timestamp

        remaining: list[dict[str, Any]] = []
        for item in self.pending_notifications:
            parsed = Internship.from_dict(item)
            if parsed.unique_key in delivered_keys or (
                parsed.canonical_url and parsed.canonical_url in delivered_urls
            ):
                continue
            remaining.append(item)
        self.pending_notifications = remaining


def merge_states(remote_state: BotState, local_state: BotState) -> BotState:
    """Merge two BotState instances without losing seen history or pending alerts."""
    merged = BotState(
        schema_version=max(remote_state.schema_version, local_state.schema_version),
        initialized=remote_state.initialized or local_state.initialized,
        last_updated=max(remote_state.last_updated, local_state.last_updated) or utc_now_iso(),
        last_scan_status=local_state.last_scan_status or remote_state.last_scan_status,
    )

    url_to_key: dict[str, str] = {}
    for source in (remote_state.seen_internships, local_state.seen_internships):
        for key, record in source.items():
            if not isinstance(record, dict):
                continue
            rec_copy = dict(record)
            rec_url = normalize_url(str(rec_copy.get("url", "")))
            target_key = url_to_key.get(rec_url, key) if rec_url else key

            if target_key not in merged.seen_internships:
                merged.seen_internships[target_key] = rec_copy
                if rec_url:
                    url_to_key[rec_url] = target_key
                continue

            existing = merged.seen_internships[target_key]
            existing_first = existing.get("first_seen_at") or ""
            incoming_first = rec_copy.get("first_seen_at") or ""
            if incoming_first and (not existing_first or incoming_first < existing_first):
                existing["first_seen_at"] = incoming_first

            existing_notified = existing.get("notified_at")
            incoming_notified = rec_copy.get("notified_at")
            if incoming_notified and (
                not existing_notified or str(incoming_notified) > str(existing_notified)
            ):
                existing["notified_at"] = incoming_notified

            for field_name, value in rec_copy.items():
                if field_name in ("first_seen_at", "notified_at"):
                    continue
                if field_name in ("is_under_scrutiny", "is_application_enabled"):
                    # Keep whichever state reflects the latest status / opened applications.
                    if existing.get("notified_at") and field_name == "is_under_scrutiny":
                        existing[field_name] = False
                    elif field_name not in existing or local_state.last_updated >= remote_state.last_updated:
                        existing[field_name] = value
                elif value and not existing.get(field_name):
                    existing[field_name] = value

    # Keep pending notifications that have not yet been marked notified in merged state.
    notified_urls = {
        normalize_url(str(rec.get("url", "")))
        for rec in merged.seen_internships.values()
        if rec.get("notified_at") and rec.get("url")
    }
    notified_keys = {
        key
        for key, rec in merged.seen_internships.items()
        if rec.get("notified_at")
    }

    candidates = [
        Internship.from_dict(item)
        for item in (*remote_state.pending_notifications, *local_state.pending_notifications)
    ]
    unsent = [
        item
        for item in candidates
        if item.unique_key not in notified_keys
        and (not item.canonical_url or item.canonical_url not in notified_urls)
    ]
    merged.enqueue_pending(unsent)
    return merged


class StateStorage:
    """File-backed atomic JSON persistence with backup recovery."""

    def __init__(self, file_path: Path | str) -> None:
        self.file_path = Path(file_path)
        self.backup_path = self.file_path.with_suffix(self.file_path.suffix + ".bak")

    def load(self) -> BotState:
        """Load persistent state from disk, recovering from backup if corrupted."""
        if not self.file_path.exists():
            logger.info("No existing state file at %s; starting fresh.", self.file_path)
            return BotState()

        try:
            return self._read_json_file(self.file_path)
        except StorageCorruptionError as exc:
            logger.error("Primary state file %s is corrupted: %s", self.file_path, exc)
            if self.backup_path.exists():
                logger.warning("Attempting recovery from backup file %s", self.backup_path)
                return self._read_json_file(self.backup_path)
            raise

    def save(self, state: BotState) -> None:
        """Atomically persist state to disk and maintain a backup of prior valid state."""
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        state.last_updated = utc_now_iso()
        serialized = json.dumps(state.to_dict(), indent=2, ensure_ascii=False) + "\n"

        if self.file_path.exists():
            try:
                self._read_json_file(self.file_path)
                shutil.copy2(self.file_path, self.backup_path)
            except StorageCorruptionError:
                logger.warning(
                    "Skipping backup update because existing %s is unreadable.",
                    self.file_path,
                )

        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{self.file_path.name}.",
            suffix=".tmp",
            dir=str(self.file_path.parent),
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.file_path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    @staticmethod
    def _read_json_file(path: Path) -> BotState:
        """Read and validate a state JSON file."""
        try:
            raw_text = path.read_text(encoding="utf-8")
            if not raw_text.strip():
                raise StorageCorruptionError(f"State file {path} is empty.")
            parsed = json.loads(raw_text)
        except (OSError, json.JSONDecodeError) as exc:
            raise StorageCorruptionError(f"Failed to parse {path}: {exc}") from exc

        return BotState.from_dict(parsed)
