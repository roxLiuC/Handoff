"""Handoff: pre-delivery checks, snapshot diffing, and reproducible ZIP packaging."""

from __future__ import annotations

__version__ = "0.1.0"


class HandoffError(Exception):
    """Base exception for expected operational and configuration errors."""
