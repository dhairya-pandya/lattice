"""LLM providers: a deterministic fake for tests and Gemini for real runs."""
from __future__ import annotations

import os

from .base import ChatReply, Entity, Extraction, Provider, Relation, ToolCall

__all__ = ["ChatReply", "Entity", "Extraction", "Provider", "Relation", "ToolCall", "get_provider"]


def get_provider(name: str | None = None) -> Provider:
    name = (name or os.environ.get("LATTICE_LLM", "fake")).lower()
    if name == "fake":
        from .fake import FakeProvider
        return FakeProvider()
    if name == "gemini":
        from .gemini import GeminiProvider
        return GeminiProvider()
    raise ValueError(f"unknown LATTICE_LLM {name!r} (use fake or gemini)")
