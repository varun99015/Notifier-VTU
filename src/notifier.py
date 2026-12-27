"""Gmail SMTP email notification builder and sender with retry logic."""

from __future__ import annotations

import html
import logging
import smtplib
import ssl
import time
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from src.config import Internship, Settings, mask_email

logger = logging.getLogger(__name__)


class NotificationError(RuntimeError):
    """Raised when an email alert cannot be delivered."""


class NotificationConfigError(NotificationError):
    """Raised when required SMTP email environment variables are missing."""


def build_email_subject(internships: list[Internship]) -> str:
    """Format the alert subject line."""
    return f"🚨 VTU Internship Alert: {len(internships)} New Internships"


def build_email_bodies(internships: list[Internship]) -> tuple[str, str]:
    """Generate both plain-text and HTML bodies for one or more internships."""
    count = len(internships)
    plural = "internship" if count == 1 else "internships"

    text_lines = [
        f"VTU InternYet Alert: {count} new Free Remote {plural} discovered.",
        "",
    ]
    for idx, item in enumerate(internships, start=1):
        status_line = f"   Status: {item.alert_reason}" if item.alert_reason else ""
        text_lines.extend(
            [
                f"{idx}. {item.title}",
                f"   Company: {item.company}",
                f"   Duration: {item.duration}",
                f"   Deadline: {item.deadline}",
                f"   Type: {item.internship_type}",
                f"   Work Mode: {item.work_mode}",
                *([status_line] if status_line else []),
                f"   Apply Link: {item.canonical_url or item.url}",
            ]
        )
        if item.description:
            text_lines.append(f"   Summary: {item.description}")
        text_lines.append("")

    cards_html: list[str] = []
    for item in internships:
        title = html.escape(item.title)
        company = html.escape(item.company or "Not Specified")
        duration = html.escape(item.duration or "Not Specified")
        deadline = html.escape(item.deadline or "Not Specified")
        internship_type = html.escape(item.internship_type or "Free")
        work_mode = html.escape(item.work_mode or "Remote")
        apply_url = html.escape(item.canonical_url or item.url, quote=True)
        reason_badge_html = ""
        if item.alert_reason:
            reason_bg = "#fef3c7" if "Scrutiny" in item.alert_reason else "#e0e7ff"
            reason_fg = "#92400e" if "Scrutiny" in item.alert_reason else "#3730a3"
            reason_badge_html = (
                f'<span style="display: inline-block; background-color: {reason_bg}; color: {reason_fg}; '
                f'font-size: 12px; font-weight: 600; padding: 3px 10px; border-radius: 999px; margin-left: 6px;">'
                f"{html.escape(item.alert_reason)}</span>"
            )
        description_html = ""
        if item.description:
            description_html = (
                "<p style=\"margin: 12px 0 0 0; color: #374151; font-size: 14px; line-height: 1.5;\">"
                f"{html.escape(item.description)}"
                "</p>"
            )

        cards_html.append(
            f"""
            <div style="border: 1px solid #dbeafe; border-radius: 12px; padding: 18px; margin-bottom: 16px; background-color: #ffffff;">
              <div style="margin-bottom: 8px;">
                <span style="display: inline-block; background-color: #2563eb; color: #ffffff; font-size: 12px; font-weight: 600; padding: 3px 10px; border-radius: 999px; margin-right: 6px;">{internship_type}</span>
                <span style="display: inline-block; background-color: #ecfdf5; color: #047857; font-size: 12px; font-weight: 600; padding: 3px 10px; border-radius: 999px;">{work_mode}</span>
                {reason_badge_html}
              </div>
              <h2 style="margin: 6px 0 4px 0; font-size: 18px; color: #111827;">{title}</h2>
              <p style="margin: 0 0 12px 0; font-size: 14px; color: #4b5563;"><strong>Company:</strong> {company}</p>
              <table style="width: 100%; border-collapse: collapse; font-size: 14px; color: #1f2937;">
                <tr>
                  <td style="padding: 4px 0; width: 140px; color: #6b7280;"><strong>Duration:</strong></td>
                  <td style="padding: 4px 0;">{duration}</td>
                </tr>
                <tr>
                  <td style="padding: 4px 0; color: #6b7280;"><strong>Deadline:</strong></td>
                  <td style="padding: 4px 0;">{deadline}</td>
                </tr>
                <tr>
                  <td style="padding: 4px 0; color: #6b7280;"><strong>Internship Type:</strong></td>
                  <td style="padding: 4px 0;">{internship_type}</td>
                </tr>
                <tr>
                  <td style="padding: 4px 0; color: #6b7280;"><strong>Work Mode:</strong></td>
                  <td style="padding: 4px 0;">{work_mode}</td>
                </tr>
              </table>
              {description_html}
              <div style="margin-top: 16px;">
                <a href="{apply_url}" style="display: inline-block; background-color: #1d4ed8; color: #ffffff; text-decoration: none; font-weight: 600; font-size: 14px; padding: 10px 18px; border-radius: 8px;">View &amp; Apply Now</a>
              </div>
            </div>
            """.strip()
        )

    html_body = f"""<!DOCTYPE html>
<html lang="en">
  <body style="margin: 0; padding: 24px; background-color: #f3f4f6; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif;">
    <div style="max-width: 680px; margin: 0 auto;">
      <div style="background-color: #1e3a8a; color: #ffffff; padding: 20px 24px; border-radius: 12px 12px 0 0;">
        <h1 style="margin: 0; font-size: 20px;">🚨 VTU Internship Alert</h1>
        <p style="margin: 6px 0 0 0; font-size: 14px; color: #dbeafe;">
          {count} new Free &amp; Remote {plural} found on VTU InternYet.
        </p>
      </div>
      <div style="background-color: #f8fafc; padding: 20px 24px; border-radius: 0 0 12px 12px; border: 1px solid #e5e7eb; border-top: none;">
        {''.join(cards_html)}
        <p style="margin: 16px 0 0 0; font-size: 12px; color: #6b7280;">
          Sent automatically by VTU Internship Alert Bot.
        </p>
      </div>
    </div>
  </body>
</html>
"""
    return "\n".join(text_lines), html_body


class EmailNotifier:
    """Sends HTML + plain-text internship alerts via Gmail SMTP with retries."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def send_internships_alert(self, internships: list[Internship]) -> None:
        """Send a combined email notification for one or more internships."""
        if not internships:
            logger.debug("No internships to notify; skipping email send.")
            return

        message = self._build_message(internships)
        self._deliver_with_retries(message, context_label=f"{len(internships)} internship(s)")

    def send_test_email(self, body_text: str = "hi") -> None:
        """Send a plain/HTML verification email using the configured SMTP credentials."""
        clean_body = (body_text or "hi").strip() or "hi"
        msg = MIMEMultipart("alternative")
        msg["Subject"] = "VTU Internship Alert Bot - Test Email"
        msg["From"] = self.settings.email_user
        msg["To"] = ", ".join(self.settings.receivers)
        msg.attach(MIMEText(clean_body, "plain", "utf-8"))
        msg.attach(
            MIMEText(
                f"<html><body><p>{html.escape(clean_body)}</p></body></html>",
                "html",
                "utf-8",
            )
        )
        self._deliver_with_retries(msg, context_label="test email")

    def _deliver_with_retries(self, message: MIMEMultipart, context_label: str) -> None:
        """Validate SMTP config and send a MIME message with exponential backoff."""
        self._validate_config()

        max_attempts = max(1, self.settings.email_max_retries)
        last_error: Exception | None = None

        for attempt in range(1, max_attempts + 1):
            try:
                logger.info(
                    "Sending email alert for %s (attempt %d/%d) to %s",
                    context_label,
                    attempt,
                    max_attempts,
                    ", ".join(mask_email(r) for r in self.settings.receivers),
                )
                self._send_via_smtp(message)
                logger.info("Email notification delivered successfully.")
                return
            except smtplib.SMTPAuthenticationError as exc:
                raise NotificationError(
                    "SMTP authentication failed. Verify EMAIL_USER and EMAIL_APP_PASSWORD."
                ) from exc
            except (smtplib.SMTPException, OSError, TimeoutError) as exc:
                last_error = exc
                logger.warning(
                    "Email delivery attempt %d/%d failed (%s).",
                    attempt,
                    max_attempts,
                    type(exc).__name__,
                )
                if attempt < max_attempts:
                    delay = self.settings.email_backoff_seconds * (2 ** (attempt - 1))
                    logger.info("Retrying email delivery in %.1f seconds...", delay)
                    time.sleep(delay)

        raise NotificationError(
            f"Failed to send email alert after {max_attempts} attempts: {type(last_error).__name__}"
        ) from last_error

    def _validate_config(self) -> None:
        missing: list[str] = []
        if not self.settings.email_user:
            missing.append("EMAIL_USER")
        if not self.settings.email_app_password:
            missing.append("EMAIL_APP_PASSWORD")
        if not self.settings.receivers:
            missing.append("EMAIL_RECEIVER")

        if missing:
            raise NotificationConfigError(
                f"Missing required email configuration: {', '.join(missing)}"
            )

    def _build_message(self, internships: list[Internship]) -> MIMEMultipart:
        subject = build_email_subject(internships)
        text_body, html_body = build_email_bodies(internships)

        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = self.settings.email_user
        msg["To"] = ", ".join(self.settings.receivers)
        msg.attach(MIMEText(text_body, "plain", "utf-8"))
        msg.attach(MIMEText(html_body, "html", "utf-8"))
        return msg

    def _send_via_smtp(self, message: MIMEMultipart) -> None:
        context = ssl.create_default_context()
        if self.settings.smtp_port == 465:
            with smtplib.SMTP_SSL(
                self.settings.smtp_host,
                self.settings.smtp_port,
                timeout=self.settings.smtp_timeout_seconds,
                context=context,
            ) as server:
                server.login(self.settings.email_user, self.settings.email_app_password)
                server.sendmail(
                    self.settings.email_user,
                    self.settings.receivers,
                    message.as_string(),
                )
        else:
            with smtplib.SMTP(
                self.settings.smtp_host,
                self.settings.smtp_port,
                timeout=self.settings.smtp_timeout_seconds,
            ) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(self.settings.email_user, self.settings.email_app_password)
                server.sendmail(
                    self.settings.email_user,
                    self.settings.receivers,
                    message.as_string(),
                )
