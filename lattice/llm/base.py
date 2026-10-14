"""Provider protocol and the shared result models."""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field

from ..loaders import RawDoc


class Entity(BaseModel):
    label: str
    name: str
    props: dict = Field(default_factory=dict)
    aliases: list[str] = Field(default_factory=list)


class Relation(BaseModel):
    src_label: str
    src: str
    rel: str
    dst_label: str
    dst: str
    quote: str = ""
    confidence: float = Field(default=1.0, ge=0, le=1)


class Extraction(BaseModel):
    entities: list[Entity] = Field(default_factory=list)
    relations: list[Relation] = Field(default_factory=list)


class ToolCall(BaseModel):
    name: str
    args: dict = Field(default_factory=dict)


class ChatReply(BaseModel):
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)


@runtime_checkable
class Provider(Protocol):
    """messages: [{"role": "system|user|assistant|tool", "content": str, "name"?: tool name}].
    tools: [{"name", "description", "parameters": JSON schema}]."""

    def extract(self, doc: RawDoc) -> Extraction: ...
    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> ChatReply: ...
    def embed(self, texts: list[str]) -> list[list[float]]: ...
