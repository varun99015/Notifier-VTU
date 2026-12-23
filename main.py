"""CLI entrypoint for VTU Internship Alert Bot."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from src.config import Settings, configure_logging
from src.monitor import InternshipMonitor
from src.notifier import EmailNotifier, NotificationError
from src.storage import StateStorage, merge_states

logger = logging.getLogger(__name__)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="VTU Internship Alert Bot - monitor Free Remote internships on VTU InternYet."
    )
    parser.add_argument(
        "--merge-state",
        nargs=3,
        metavar=("REMOTE_JSON", "LOCAL_JSON", "OUTPUT_JSON"),
        help="Safely merge two state JSON files (used during concurrent bot-data branch pushes).",
    )
    parser.add_argument(
        "--test-email",
        nargs="?",
        const="hi",
        default=None,
        metavar="MESSAGE",
        help="Send a test email using configured SMTP secrets and exit.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the monitoring bot or utility subcommand."""
    args = parse_args(argv)
    settings = Settings.from_env()
    configure_logging(settings.log_level)

    if args.test_email is not None:
        try:
            EmailNotifier(settings).send_test_email(args.test_email)
        except NotificationError as exc:
            logger.error("Test email failed: %s", exc)
            return 1
        return 0

    if args.merge_state:
        remote_path, local_path, output_path = (Path(p) for p in args.merge_state)
        remote_state = StateStorage(remote_path).load()
        local_state = StateStorage(local_path).load()
        merged = merge_states(remote_state, local_state)
        StateStorage(output_path).save(merged)
        logger.info(
            "Merged state saved to %s (%d seen, %d pending).",
            output_path,
            len(merged.seen_internships),
            len(merged.pending_notifications),
        )
        return 0

    monitor = InternshipMonitor(settings)
    result = monitor.run()

    logger.info(
        "Run summary: success=%s first_run=%s scraped=%d new=%d notified=%d pending=%d",
        result.success,
        result.is_first_run,
        result.scraped_count,
        result.new_count,
        result.notified_count,
        result.pending_count,
    )

    if not result.success:
        logger.error("Monitor run completed with errors: %s", result.error_message)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
