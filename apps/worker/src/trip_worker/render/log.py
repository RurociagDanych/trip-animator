"""Shared logger for the render package."""

import logging

# Keep the historical runner logger name so existing log filters keep matching.
logger = logging.getLogger("trip_worker.runner")
