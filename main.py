"""Bluesky Content Cleanup Tool

A Python script that automatically deletes old posts, reposts, and likes from Bluesky
based on a configurable age threshold. Designed to help keep your feed fresh by
cleaning up content older than a specified number of days.

Features:
- Colored logging with configurable levels
- Dry run mode for safe testing
- Flexible date range configuration
- Handles multiple content types (posts, reposts, likes)
- Proper error handling and input validation

Environment Variables:
- USERNAME: Bluesky username/handle (required)
- PASSWORD: Bluesky app password (required)
- DRY_RUN: 'true' for testing, 'false' for actual deletion (default: 'true')
- DAYS_AGO: Number of days back to delete content (default: 90)
- LOG_LEVEL: Logging level - DEBUG, INFO, WARNING, ERROR (default: 'INFO')

Usage:
    uv run --env-file .env main.py

Author: Danielle Heberling
"""

import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from atproto import Client, exceptions

DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_DAYS_AGO = 90
DEFAULT_DRY_RUN = "true"
BATCH_SIZE = 100
COLLECTION_PREFIX = "app.bsky.feed."
LOG_SEPARATOR = "=" * 75


@dataclass
class CleanupResult:
    """Counts of deleted, failed, and previewed cleanup records."""

    deleted: int = 0
    failed: int = 0
    would_delete: int = 0


class ColorFormatter(logging.Formatter):
    """Custom logging formatter that adds colors to log levels for better readability."""

    COLORS = {
        "DEBUG": "\033[38;5;208m",  # Orange
        "INFO": "\033[36m",  # Cyan
        "WARNING": "\033[33m",  # Yellow
        "ERROR": "\033[31m",  # Red
        "CRITICAL": "\033[35m",  # Magenta
    }
    RESET = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        """Format log record with color codes for the log level.

        Args:
            record: The log record to format

        Returns:
            Formatted log message with color codes
        """
        log_color = self.COLORS.get(record.levelname, "")
        record.levelname = f"{log_color}[{record.levelname}]{self.RESET}"
        return super().format(record)


def setup_logging() -> logging.Logger:
    """Set up color logging with configurable level.

    Returns:
        Configured logger instance
    """
    log_level = os.getenv("LOG_LEVEL", DEFAULT_LOG_LEVEL).upper()
    logger = logging.getLogger(__name__)
    logger.setLevel(getattr(logging, log_level))

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(ColorFormatter("%(levelname)s %(message)s"))
    logger.addHandler(console_handler)

    logger.propagate = False

    logger.info(f"ℹ️ Log level set to {log_level}")
    return logger


def validate_environment() -> None:
    """Validate required environment variables are present and valid.

    Raises:
        SystemExit: If required variables are missing or invalid
    """
    required_vars = ["USERNAME", "PASSWORD"]
    missing_vars = [var for var in required_vars if not os.getenv(var)]

    if missing_vars:
        print(
            f"❌ Missing required environment variables: {', '.join(missing_vars)}"
        )
        raise SystemExit(1)

    days_ago_str = os.getenv("DAYS_AGO", str(DEFAULT_DAYS_AGO))
    try:
        days_ago = int(days_ago_str)
        if days_ago < 0:
            print("❌ DAYS_AGO must be a non-negative integer")
            raise SystemExit(1)
    except ValueError:
        print(f"❌ DAYS_AGO must be a valid integer, got: {days_ago_str}")
        raise SystemExit(1) from None


def authenticate_client(logger: logging.Logger) -> tuple[Client, str]:
    """Authenticate with Bluesky and return client and repo.

    Args:
        logger: Logger instance for output

    Returns:
        Tuple of (authenticated_client, repo_name)

    Raises:
        SystemExit: If authentication fails
    """
    client = Client()
    repo = os.getenv("USERNAME", "")
    password = os.getenv("PASSWORD", "")

    logger.info("⏳ Logging in...")

    try:
        client.login(repo, password)
        logger.info("😎 Login successful!")
        return client, repo
    except exceptions.AtProtocolError as e:
        logger.error(f"Failed to login: {e}")
        raise SystemExit(1) from e


def fetch_and_process(
    collection_name: str, client: Client, repo: str, logger: logging.Logger
) -> CleanupResult:
    """Fetch and process items from a specific collection for deletion.

    Args:
        collection_name: Type of collection to process ('post', 'repost', 'like')
        client: Authenticated Bluesky client
        repo: Repository/username to process
        logger: Logger instance for output

    Returns:
        Counts of deleted, failed, and previewed records.

    Raises:
        SystemExit: If fetching records fails
    """
    collection_url = COLLECTION_PREFIX + collection_name

    logger.info(f"🏁 Starting to process {collection_name}s")
    try:
        items = []
        cursor = None

        while True:
            result = client.com.atproto.repo.list_records(
                params={
                    "repo": repo,
                    "collection": collection_url,
                    "limit": BATCH_SIZE,
                    "cursor": cursor,
                    "reverse": True,
                }
            )

            items.extend(result.records)

            if not result.cursor:
                break
            cursor = result.cursor

        logger.info(f"⭐️ Fetched {len(items)} {collection_name}s total")
    except exceptions.AtProtocolError as e:
        logger.error(f"Failed to get {collection_name}s: {e}")
        raise SystemExit(1) from e

    try:
        num_days = int(os.getenv("DAYS_AGO", str(DEFAULT_DAYS_AGO)))
    except ValueError:
        logger.error("DAYS_AGO must be a valid integer")
        raise SystemExit(1) from None

    target_date = datetime.now(UTC) - timedelta(days=num_days)
    logger.info(
        f"🗓️ Target date: {target_date.strftime('%Y-%m-%dT%H:%M:%S.%fZ')}"
    )

    client_method = f"delete_{collection_name}"
    counts = CleanupResult()
    dry_run = os.getenv("DRY_RUN", DEFAULT_DRY_RUN).lower() == "true"

    for item in items:
        # list_records types value as any record kind; feed records
        # always carry created_at.
        created_at = getattr(item.value, "created_at", None)
        if not isinstance(created_at, str):
            raise ValueError("Record is missing a created_at timestamp")
        item_timestamp = datetime.fromisoformat(created_at)
        if item_timestamp.tzinfo is None:
            raise ValueError("Record timestamp must include a timezone")
        item_timestamp = item_timestamp.astimezone(UTC)

        # Break early to save some cycles if current post is after target date
        if item_timestamp > target_date:
            break

        if not dry_run:
            try:
                logger.info(
                    f"⏳ Deleting {collection_name} from {item_timestamp.strftime('%Y-%m-%d %H:%M:%S')}..."
                )
                logger.info(f"🔗 URI: {item.uri}")

                logger.debug(
                    f"📋 Item details:\n{item.model_dump_json(indent=2)}"
                )

                getattr(client, client_method)(item.uri)

            except exceptions.AtProtocolError as e:
                counts.failed += 1
                logger.error(
                    f"❌ Failed to delete {collection_name} {item.uri}: {e}"
                )
                logger.error(f"💥 AtProtocolError details: {str(e)}")
                logger.info(LOG_SEPARATOR)
                # Continue processing other items even if one fails
                continue
            except Exception as e:
                counts.failed += 1
                logger.error(
                    f"💀 Unexpected error deleting {collection_name} {item.uri}: {e}"
                )
                logger.info(LOG_SEPARATOR)
                continue
            else:
                counts.deleted += 1
                logger.info(
                    f"🎉 {collection_name.title()} deleted successfully! ✅"
                )
                logger.info(LOG_SEPARATOR)
        else:
            logger.warning(
                f"🔄 DRY RUN: Would delete {collection_name} from {item_timestamp.strftime('%Y-%m-%d %H:%M:%S')}"
            )
            logger.warning(f"🔗 URI: {item.uri}")
            logger.warning(f"📅 Created: {created_at}")

            logger.debug(
                f"📋 Item details (dry run):\n{item.model_dump_json(indent=2)}"
            )

            logger.info(LOG_SEPARATOR)
            counts.would_delete += 1

    if dry_run:
        logger.info(
            f"🔄 DRY RUN: {counts.would_delete} {collection_name}s would be deleted"
        )
    else:
        logger.info(
            f"{collection_name.title()}s: {counts.deleted} deleted, {counts.failed} failed"
        )
    logger.info(LOG_SEPARATOR)
    return counts


def main() -> None:
    """Main function to orchestrate the Bluesky cleanup process.

    Validates environment, sets up logging, authenticates with Bluesky,
    and processes posts, reposts, and likes for deletion based on age.

    Raises:
        SystemExit: If validation, authentication, fetching, or deletion
            fails. Deletion failures are reported after all collections.
    """
    validate_environment()
    logger = setup_logging()
    client, repo = authenticate_client(logger)

    totals = CleanupResult()
    for collection in ("post", "repost", "like"):
        result = fetch_and_process(collection, client, repo, logger)
        totals.deleted += result.deleted
        totals.failed += result.failed
        totals.would_delete += result.would_delete

    if totals.failed:
        logger.error(
            f"Cleanup incomplete: {totals.deleted} deleted, {totals.failed} failed"
        )
        raise SystemExit(1)

    if os.getenv("DRY_RUN", DEFAULT_DRY_RUN).lower() == "true":
        logger.info(
            f"🔄 DRY RUN total: {totals.would_delete} records would be deleted"
        )
    else:
        logger.info(
            f"Cleanup total: {totals.deleted} deleted, {totals.failed} failed"
        )


if __name__ == "__main__":
    main()
