"""Quota burn-rate and limit-ETA analytics."""

from .pace import (
    PaceReport,
    PaceStatus,
    QuotaSample,
    attach_pace_reports,
    evaluate_pace,
    format_duration_compact,
)

__all__ = [
    "PaceReport",
    "PaceStatus",
    "QuotaSample",
    "attach_pace_reports",
    "evaluate_pace",
    "format_duration_compact",
]
