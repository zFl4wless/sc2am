"""
Logging configuration for sc2am.
"""

import logging
import sys
from pathlib import Path
from typing import Optional

DIAGNOSTIC_HINT = (
    "For diagnostics, rerun with 'sc2am --log-level DEBUG download URL' or "
    "'sc2am --log-level DEBUG batch FILE', using the same URL/file and options."
)


def setup_logging(log_level: str = "INFO", log_file: Optional[Path] = None) -> logging.Logger:
    """
    Set up logging with both console and optional file handlers.

    Args:
        log_level: Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
        log_file: Optional path to log file

    Returns:
        Logger instance
    """
    logger = logging.getLogger("sc2am")
    requested_level = getattr(logging, log_level.upper(), logging.INFO)
    logger.setLevel(requested_level)
    logger.propagate = False

    # Remove existing handlers
    logger.handlers.clear()

    # Keep normal progress clean, but make explicitly requested DEBUG output usable.
    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setLevel(
        logging.DEBUG if requested_level == logging.DEBUG else max(requested_level, logging.WARNING)
    )
    if requested_level != logging.DEBUG:
        console_handler.addFilter(lambda record: not getattr(record, "diagnostic_only", False))
    console_formatter = logging.Formatter("%(levelname)s: %(message)s")
    console_handler.setFormatter(console_formatter)
    logger.addHandler(console_handler)

    # File handler (if specified)
    if log_file:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file)
        file_handler.setLevel(requested_level)
        file_formatter = logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
        file_handler.setFormatter(file_formatter)
        logger.addHandler(file_handler)

    return logger
