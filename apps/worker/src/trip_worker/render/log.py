"""Shared logger for the render package."""

import logging

# Same name as the runner logger, so log filters and caplog by name keep matching.
logger = logging.getLogger("trip_worker.runner")
