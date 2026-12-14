"""Per-download logging configuration for NeuroDataHub CLI."""

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


def get_logger(name: str) -> logging.Logger:
    """Get a logger instance for the given name."""
    return logging.getLogger(f"neurodatahub.{name}")


def setup_download_logger(
    dataset_id: str, log_dir: Optional[Path] = None
) -> Optional[str]:
    """Set up a per-download logger for tracking individual download sessions.

    Args:
        dataset_id: Dataset identifier for naming the log file
        log_dir: Directory for log files. If None, uses ~/.neurodatahub/logs/

    Returns:
        Path to the download log file (as string), or None if setup fails
    """
    if log_dir is None:
        log_dir = Path.home() / ".neurodatahub" / "logs"

    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        get_logger("download_logger").warning(
            f"Could not create download log directory: {e}"
        )
        return None

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    log_file = log_dir / f"{dataset_id}_{timestamp}.log"

    download_logger = logging.getLogger(f"neurodatahub.download.{dataset_id}")
    download_logger.setLevel(logging.DEBUG)
    download_logger.propagate = False

    # Close and clear any pre-existing handlers for this logger
    for existing_handler in download_logger.handlers[:]:
        existing_handler.close()
        download_logger.removeHandler(existing_handler)

    try:
        file_handler = logging.FileHandler(log_file)
        file_handler.setLevel(logging.DEBUG)

        log_format = (
            "%(asctime)s - %(levelname)s - %(funcName)s:%(lineno)d - %(message)s"
        )
        file_handler.setFormatter(logging.Formatter(log_format))
        download_logger.addHandler(file_handler)

        download_logger.info(f"=== Download session started for {dataset_id} ===")
        download_logger.info(f"Log file: {log_file}")

        return str(log_file)

    except (IOError, PermissionError) as e:
        get_logger("download_logger").warning(f"Could not set up download logger: {e}")
        return None


def close_download_logger(dataset_id: str) -> None:
    """Close and clean up a per-download logger.

    Args:
        dataset_id: Dataset identifier for the logger to close
    """
    download_logger = logging.getLogger(f"neurodatahub.download.{dataset_id}")

    try:
        if download_logger.handlers:
            download_logger.info(f"=== Download session ended for {dataset_id} ===")

        for handler in download_logger.handlers[:]:
            handler.close()
            download_logger.removeHandler(handler)

    except Exception as e:
        get_logger("download_logger").warning(f"Error closing download logger: {e}")


def get_download_logger(dataset_id: str) -> logging.Logger:
    """Get the logger for a specific download session.

    Args:
        dataset_id: Dataset identifier

    Returns:
        Logger instance for the download session
    """
    return logging.getLogger(f"neurodatahub.download.{dataset_id}")
