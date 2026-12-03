"""Compatibility re-export for the strength-set parser.

The implementation lives in preprocessing so coach context can resolve
exercise names without importing the Garmin ingestion package.
"""
from src.preprocessing.strength_training import (
    label_strength_payload,
    parse_strength_training,
    strength_for_coach_context,
)

__all__ = [
    "label_strength_payload",
    "parse_strength_training",
    "strength_for_coach_context",
]
