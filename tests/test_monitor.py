"""Unit tests for monitoring workflow, deduplication, and SMTP email notifications."""

from __future__ import annotations

import logging
import smtplib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.config import Internship, Settings
from src.monitor import InternshipMonitor
from src.notifier import (
    EmailNotifier,
    NotificationConfigError,
    NotificationError,
    build_email_bodies,
    build_email_subject,
)
from src.scraper import ScraperError
from src.storage import StateStorage


def _make_internship(item_id: str, title: str = "Backend Intern", company: str = "Acme") -> Internship:
    slug = f"{item_id}-{title.lower().replace(' ', '-')}"
    return Internship(
        id=item_id,
        slug=slug,
        title=title,
        company=company,
        url=f"https://vtu.internyet.in/internships/{slug}",
        duration="3 month",
        deadline="2026-12-31",
        internship_type="Free",
        work_mode="Remote",
        description="Work on real-world APIs remotely.",
    )


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        state_file_path=tmp_path / "internships.json",
        email_user="bot@gmail.com",
        email_app_password="super-secret-app-password",
        email_receiver="student@gmail.com",
        email_max_retries=3,
        email_backoff_seconds=0.1,
    )


def test_first_execution_saves_baseline_without_sending_emails(tmp_path: Path):
    settings = _make_settings(tmp_path)
    baseline = [_make_internship("1", "Role One"), _make_internship("2", "Role Two")]

    scraper = MagicMock()
    scraper.scrape.return_value = baseline
    notifier = MagicMock()

    monitor = InternshipMonitor(
        settings=settings,
        scraper=scraper,
        storage=StateStorage(settings.state_file_path),
        notifier=notifier,
    )

    result = monitor.run()

    assert result.success is True
    assert result.is_first_run is True
    assert result.scraped_count == 2
    assert result.new_count == 0
    assert result.notified_count == 0
    notifier.send_internships_alert.assert_not_called()

    saved = StateStorage(settings.state_file_path).load()
    assert saved.initialized is True
    assert set(saved.seen_internships.keys()) == {"1", "2"}


def test_new_and_duplicate_internships_across_runs(tmp_path: Path):
    settings = _make_settings(tmp_path)
    storage = StateStorage(settings.state_file_path)
    scraper = MagicMock()
    notifier = MagicMock()
    monitor = InternshipMonitor(settings, scraper=scraper, storage=storage, notifier=notifier)

    # Run 1: baseline
    scraper.scrape.return_value = [_make_internship("1", "Initial Role")]
    monitor.run()

    # Run 2: includes existing + duplicate + two brand new internships
    new_a = _make_internship("2", "AI Intern", "OpenCo")
    new_b = _make_internship("3", "DevOps Intern", "CloudCo")
    scraper.scrape.return_value = [
        _make_internship("1", "Initial Role"),
        new_a,
        new_a,  # duplicate inside same batch
        new_b,
    ]
    result2 = monitor.run()

    assert result2.success is True
    assert result2.is_first_run is False
    assert result2.new_count == 2
    assert result2.notified_count == 2
    assert result2.pending_count == 0
    notifier.send_internships_alert.assert_called_once()
    sent_items = notifier.send_internships_alert.call_args.args[0]
    assert [i.id for i in sent_items] == ["2", "3"]

    # Run 3: exact same listings -> 0 new, 0 emails
    notifier.reset_mock()
    result3 = monitor.run()
    assert result3.success is True
    assert result3.new_count == 0
    assert result3.notified_count == 0
    notifier.send_internships_alert.assert_not_called()


def test_email_failure_queues_pending_and_recovers_next_run(tmp_path: Path):
    settings = _make_settings(tmp_path)
    storage = StateStorage(settings.state_file_path)
    scraper = MagicMock()
    notifier = MagicMock()
    monitor = InternshipMonitor(settings, scraper=scraper, storage=storage, notifier=notifier)

    # Run 1: baseline
    scraper.scrape.return_value = [_make_internship("1", "Baseline")]
    monitor.run()

    # Run 2: new internship found, SMTP fails
    new_item = _make_internship("2", "Security Intern")
    scraper.scrape.return_value = [_make_internship("1", "Baseline"), new_item]
    notifier.send_internships_alert.side_effect = NotificationError("SMTP down")

    res2 = monitor.run()
    assert res2.success is False
    assert res2.new_count == 1
    assert res2.pending_count == 1

    # Run 3: no new scrape additions, SMTP recovers -> queued item delivered
    notifier.send_internships_alert.side_effect = None
    res3 = monitor.run()
    assert res3.success is True
    assert res3.new_count == 0
    assert res3.notified_count == 1
    assert res3.pending_count == 0
    sent_items = notifier.send_internships_alert.call_args.args[0]
    assert [i.id for i in sent_items] == ["2"]


def test_scraper_failure_preserves_existing_database(tmp_path: Path):
    settings = _make_settings(tmp_path)
    storage = StateStorage(settings.state_file_path)
    scraper = MagicMock()
    notifier = MagicMock()
    monitor = InternshipMonitor(settings, scraper=scraper, storage=storage, notifier=notifier)

    # Run 1: baseline
    scraper.scrape.return_value = [_make_internship("10", "Existing Role")]
    monitor.run()

    # Run 2: scraper fails
    scraper.scrape.side_effect = ScraperError("Connection timed out")
    res2 = monitor.run()

    assert res2.success is False
    assert "Connection timed out" in res2.error_message
    saved = storage.load()
    assert "10" in saved.seen_internships
    notifier.send_internships_alert.assert_not_called()


def test_email_formatting_contains_required_fields_and_escapes_html():
    items = [
        _make_internship("1", "Python <script>alert(1)</script> Intern", "Acme & Co"),
        _make_internship("2", "Data Intern", "Beta Labs"),
    ]
    subject = build_email_subject(items)
    assert subject == "🚨 VTU Internship Alert: 2 New Internships"

    text_body, html_body = build_email_bodies(items)
    assert "Acme & Co" in text_body
    assert "3 month" in text_body
    assert "2026-12-31" in text_body
    assert "Free" in text_body
    assert "Remote" in text_body
    assert "https://vtu.internyet.in/internships/2-data-intern" in text_body

    assert "<script>" not in html_body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_body
    assert "Acme &amp; Co" in html_body
    assert "View &amp; Apply Now" in html_body


def test_notifier_retries_transient_smtp_error_and_masks_credentials(tmp_path: Path, caplog):
    settings = _make_settings(tmp_path)
    notifier = EmailNotifier(settings)
    items = [_make_internship("50", "Cloud Intern")]

    smtp_instance = MagicMock()
    smtp_instance.__enter__.return_value = smtp_instance
    smtp_instance.sendmail.side_effect = [
        smtplib.SMTPServerDisconnected("temporary drop"),
        None,
    ]

    with (
        caplog.at_level(logging.INFO),
        patch("src.notifier.smtplib.SMTP_SSL", return_value=smtp_instance) as mock_smtp,
        patch("src.notifier.time.sleep") as mock_sleep,
    ):
        notifier.send_internships_alert(items)

    assert mock_smtp.call_count == 2
    assert smtp_instance.login.call_count == 2
    mock_sleep.assert_called_once_with(0.1)
    assert settings.email_app_password not in caplog.text
    assert settings.email_user not in caplog.text


def test_notifier_missing_credentials_raises_config_error(tmp_path: Path):
    settings = Settings(
        state_file_path=tmp_path / "internships.json",
        email_user="",
        email_app_password="",
        email_receiver="",
    )
    notifier = EmailNotifier(settings)
    with pytest.raises(NotificationConfigError):
        notifier.send_internships_alert([_make_internship("1")])


def test_notifier_send_test_email_delivers_message(tmp_path: Path):
    settings = _make_settings(tmp_path)
    notifier = EmailNotifier(settings)

    smtp_instance = MagicMock()
    smtp_instance.__enter__.return_value = smtp_instance

    with patch("src.notifier.smtplib.SMTP_SSL", return_value=smtp_instance):
        notifier.send_test_email("hi")

    smtp_instance.login.assert_called_once_with(
        settings.email_user, settings.email_app_password
    )
    smtp_instance.sendmail.assert_called_once()
    raw_msg = smtp_instance.sendmail.call_args.args[2]
    assert "Test Email" in raw_msg
    assert "hi" in raw_msg


def test_under_scrutiny_waits_then_notifies_when_opened(tmp_path: Path):
    settings = _make_settings(tmp_path)
    storage = StateStorage(settings.state_file_path)
    scraper = MagicMock()
    notifier = MagicMock()
    monitor = InternshipMonitor(settings, scraper=scraper, storage=storage, notifier=notifier)

    # Run 1: baseline
    scraper.scrape.return_value = [_make_internship("1", "Baseline")]
    monitor.run()

    # Run 2: new listing arrives but is Under Scrutiny -> stored quietly, 0 emails
    scrutiny_item = _make_internship("2", "Cloud AWS Intern")
    scrutiny_item.is_under_scrutiny = True
    scraper.scrape.return_value = [_make_internship("1", "Baseline"), scrutiny_item]
    res2 = monitor.run()

    assert res2.success is True
    assert res2.new_count == 0
    assert res2.notified_count == 0
    notifier.send_internships_alert.assert_not_called()
    assert storage.load().seen_internships["2"]["is_under_scrutiny"] is True

    # Run 3: listing transitions from Under Scrutiny -> Apply Now -> alerts!
    opened_item = _make_internship("2", "Cloud AWS Intern")
    opened_item.is_under_scrutiny = False
    scraper.scrape.return_value = [_make_internship("1", "Baseline"), opened_item]
    res3 = monitor.run()

    assert res3.success is True
    assert res3.new_count == 1
    assert res3.notified_count == 1
    notifier.send_internships_alert.assert_called_once()
    sent_item = notifier.send_internships_alert.call_args.args[0][0]
    assert sent_item.id == "2"
    assert "Was Under Scrutiny" in sent_item.alert_reason

    text_body, html_body = build_email_bodies([sent_item])
    assert "Was Under Scrutiny" in text_body
    assert "Was Under Scrutiny" in html_body


def test_legacy_records_backfill_scrutiny_without_false_alerts(tmp_path: Path):
    settings = _make_settings(tmp_path)
    storage = StateStorage(settings.state_file_path)

    # Simulate legacy state saved before is_under_scrutiny existed.
    legacy_state = storage.load()
    legacy_state.initialized = True
    legacy_state.last_scan_status = "success"
    legacy_state.seen_internships["10"] = {
        "id": "10",
        "slug": "10-existing-open",
        "url": "https://vtu.internyet.in/internships/10-existing-open",
        "title": "Existing Open",
        "company": "Acme",
        "duration": "3 month",
        "deadline": "2026-12-31",
        "internship_type": "Free",
        "work_mode": "Remote",
    }
    legacy_state.seen_internships["11"] = {
        "id": "11",
        "slug": "11-existing-scrutiny",
        "url": "https://vtu.internyet.in/internships/11-existing-scrutiny",
        "title": "Existing Scrutiny",
        "company": "Beta",
        "duration": "3 month",
        "deadline": "2026-12-31",
        "internship_type": "Free",
        "work_mode": "Remote",
    }
    storage.save(legacy_state)

    open_item = _make_internship("10", "Existing Open")
    open_item.is_under_scrutiny = False
    scrutiny_item = _make_internship("11", "Existing Scrutiny")
    scrutiny_item.is_under_scrutiny = True

    scraper = MagicMock()
    scraper.scrape.return_value = [open_item, scrutiny_item]
    notifier = MagicMock()
    monitor = InternshipMonitor(settings, scraper=scraper, storage=storage, notifier=notifier)

    # Backfill run: 0 alerts
    res1 = monitor.run()
    assert res1.success is True
    assert res1.new_count == 0
    notifier.send_internships_alert.assert_not_called()

    # Next run: item 11 opens -> alerts only for item 11!
    scrutiny_opened = _make_internship("11", "Existing Scrutiny")
    scrutiny_opened.is_under_scrutiny = False
    scraper.scrape.return_value = [open_item, scrutiny_opened]
    res2 = monitor.run()
    assert res2.success is True
    assert res2.new_count == 1
    assert res2.notified_count == 1
    assert notifier.send_internships_alert.call_args.args[0][0].id == "11"
