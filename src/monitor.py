"""Core monitoring workflow coordinating scraping, diffing, storage, and alerts."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from src.config import Internship, Settings
from src.notifier import EmailNotifier, NotificationError
from src.scraper import InternshipScraper, ScraperError
from src.storage import BotState, StateStorage, utc_now_iso

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class MonitorResult:
    """Summary of a single monitoring run."""

    success: bool
    is_first_run: bool = False
    scraped_count: int = 0
    new_count: int = 0
    notified_count: int = 0
    pending_count: int = 0
    new_internships: list[Internship] = field(default_factory=list)
    error_message: str = ""


class InternshipMonitor:
    """Coordinates scraping, new-listing detection, persistence, and email alerts."""

    def __init__(
        self,
        settings: Settings,
        scraper: InternshipScraper | None = None,
        storage: StateStorage | None = None,
        notifier: EmailNotifier | None = None,
    ) -> None:
        self.settings = settings
        self.scraper = scraper or InternshipScraper(settings)
        self.storage = storage or StateStorage(settings.state_file_path)
        self.notifier = notifier or EmailNotifier(settings)

    def run(self) -> MonitorResult:
        """Execute one full monitoring cycle safely."""
        state = self.storage.load()
        is_first_run = not state.initialized

        try:
            listings = self.scraper.scrape()
        except (ScraperError, Exception) as exc:
            logger.error("Monitoring scrape failed; preserving previous database: %s", exc)
            # Still attempt to flush any queued notifications from previous runs.
            pending_count = len(state.pending_notifications)
            notified_count = 0
            if state.pending_notifications:
                pending_count, notified_count = self._flush_pending_notifications(state)
            return MonitorResult(
                success=False,
                is_first_run=is_first_run,
                scraped_count=0,
                new_count=0,
                notified_count=notified_count,
                pending_count=pending_count,
                error_message=str(exc),
            )

        deduped_listings = self._deduplicate_batch(listings)
        now = utc_now_iso()

        if is_first_run:
            logger.info(
                "First execution detected. Saving %d baseline internship(s) without sending alerts.",
                len(deduped_listings),
            )
            for item in deduped_listings:
                state.record_internship(item, seen_at=now, notified_at=None, baseline=True)
            state.initialized = True
            state.last_scan_status = "success"
            self.storage.save(state)
            return MonitorResult(
                success=True,
                is_first_run=True,
                scraped_count=len(deduped_listings),
                new_count=0,
                notified_count=0,
                pending_count=len(state.pending_notifications),
            )

        alertable_internships: list[Internship] = []
        state_changed = False

        for item in deduped_listings:
            existing_key, existing_record = state.find_seen_record(item)
            if existing_record is None:
                if item.is_open_for_application:
                    item.alert_reason = "New Listing"
                    state.record_internship(item, seen_at=now, notified_at=None, baseline=False)
                    alertable_internships.append(item)
                else:
                    logger.info(
                        "Saving Under Scrutiny/disabled listing quietly until applications open: %s",
                        item.title,
                    )
                    state.record_internship(item, seen_at=now, notified_at=None, baseline=False)
                state_changed = True
                continue

            if "is_under_scrutiny" not in existing_record:
                # Legacy record from before scrutiny tracking: backfill silently without alerting.
                existing_record["is_under_scrutiny"] = item.is_under_scrutiny
                existing_record["is_application_enabled"] = item.is_application_enabled
                state_changed = True
                continue

            was_open = bool(existing_record.get("is_application_enabled", True)) and not bool(
                existing_record.get("is_under_scrutiny", False)
            )
            if not was_open and item.is_open_for_application:
                logger.info(
                    "Previously Under Scrutiny listing is now open for Apply Now: %s",
                    item.title,
                )
                item.alert_reason = "Applications Opened (Was Under Scrutiny)"
                state.record_internship(
                    item,
                    seen_at=now,
                    notified_at=None,
                    baseline=False,
                    storage_key=existing_key,
                )
                alertable_internships.append(item)
                state_changed = True
            elif (
                bool(existing_record.get("is_under_scrutiny", False)) != item.is_under_scrutiny
                or bool(existing_record.get("is_application_enabled", True)) != item.is_application_enabled
            ):
                state.record_internship(
                    item,
                    seen_at=now,
                    notified_at=existing_record.get("notified_at"),
                    baseline=bool(existing_record.get("baseline", False)),
                    storage_key=existing_key,
                )
                state_changed = True

        if alertable_internships:
            logger.info("Detected %d alertable internship(s).", len(alertable_internships))
            state.enqueue_pending(alertable_internships)
            # Persist newly detected items immediately so email failures never lose them.
            state.last_scan_status = "pending_notification"
            self.storage.save(state)
        else:
            logger.info("No new Apply Now internships found among %d listings.", len(deduped_listings))

        if not state.pending_notifications:
            prev_status = state.last_scan_status
            state.last_scan_status = "success"
            if state_changed or prev_status != "success":
                self.storage.save(state)
            return MonitorResult(
                success=True,
                is_first_run=False,
                scraped_count=len(deduped_listings),
                new_count=len(alertable_internships),
                notified_count=0,
                pending_count=0,
                new_internships=alertable_internships,
            )

        remaining_pending, notified_count, email_error = self._deliver_pending(state)
        if email_error:
            return MonitorResult(
                success=False,
                is_first_run=False,
                scraped_count=len(deduped_listings),
                new_count=len(alertable_internships),
                notified_count=0,
                pending_count=remaining_pending,
                new_internships=alertable_internships,
                error_message=email_error,
            )

        return MonitorResult(
            success=True,
            is_first_run=False,
            scraped_count=len(deduped_listings),
            new_count=len(alertable_internships),
            notified_count=notified_count,
            pending_count=remaining_pending,
            new_internships=alertable_internships,
        )

    def _deliver_pending(self, state: BotState) -> tuple[int, int, str]:
        """Deliver all pending notifications and update persistent state."""
        pending_items = state.get_pending_internships()
        if not pending_items:
            return 0, 0, ""

        try:
            self.notifier.send_internships_alert(pending_items)
        except NotificationError as exc:
            logger.error("Email delivery failed; keeping %d pending alert(s): %s", len(pending_items), exc)
            state.last_scan_status = "email_failed"
            self.storage.save(state)
            return len(state.pending_notifications), 0, str(exc)

        state.mark_pending_delivered(pending_items)
        state.last_scan_status = "success"
        self.storage.save(state)
        return 0, len(pending_items), ""

    def _flush_pending_notifications(self, state: BotState) -> tuple[int, int]:
        """Try delivering previously queued alerts when current scrape failed."""
        pending_count, notified_count, _ = self._deliver_pending(state)
        return pending_count, notified_count

    @staticmethod
    def _deduplicate_batch(listings: list[Internship]) -> list[Internship]:
        """Remove duplicate listings within a single scrape batch."""
        unique: list[Internship] = []
        seen_ids: set[str] = set()
        seen_urls: set[str] = set()

        for item in listings:
            url_key = item.canonical_url
            if item.unique_key in seen_ids or (url_key and url_key in seen_urls):
                continue
            seen_ids.add(item.unique_key)
            if url_key:
                seen_urls.add(url_key)
            unique.append(item)

        return unique
