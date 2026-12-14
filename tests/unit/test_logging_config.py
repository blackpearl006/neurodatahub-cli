"""Unit tests for per-download logging configuration."""

from pathlib import Path

from neurodatahub.logging_config import (
    close_download_logger,
    get_download_logger,
    setup_download_logger,
)


class TestDownloadLogging:
    """Test per-download logger setup, isolation, and cleanup."""

    def test_download_logger_captures_info_and_debug_without_duplication(
        self, temp_dir
    ):
        log_path = setup_download_logger("HBN", log_dir=temp_dir)
        assert log_path is not None

        dl_logger = get_download_logger("HBN")
        dl_logger.debug("debug message")
        dl_logger.info("info message")
        dl_logger.error("error message")

        close_download_logger("HBN")

        content = Path(log_path).read_text(encoding="utf-8")
        assert content.count("=== Download session started for HBN ===") == 1
        assert content.count("=== Download session ended for HBN ===") == 1
        assert "debug message" in content
        assert "info message" in content
        assert "error message" in content
