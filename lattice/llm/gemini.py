"""Gemini adapter (google-genai): structured JSON extraction, function calling, embeddings."""
from __future__ import annotations

import json
import os

from google import genai
from google.genai import types

from ..loaders import RawDoc
from .base import ChatReply, Extraction, ToolCall

EXTRACT_PROMPT = """You extract an organizational knowledge graph from one document.
Allowed entity labels: Person, Team, Client, Project, Decision, Task, Commitment, File.
Allowed relations: MEMBER_OF, MANAGES, OWNS, WORKS_ON, ACCOUNT_FOR (Person->Client), FOR_CLIENT (Project->Client),
DECIDED (Person->Decision), SUPERSEDES (Decision->Decision), ASSIGNED (Person->Task), PART_OF (Task->Project),
PROMISED_TO (Commitment->Client), RESPONSIBLE (Person->Commitment), DEPENDS_ON (Project->Project).
Entity name rules: Decision name = its summary, Task name = its title, Commitment name = its summary, File name = path.
Put dates/status/rationale/email/role in props. Every relation needs a verbatim supporting quote and a confidence 0-1.
Only state facts the document supports. Document title: {title}

{text}"""


class GeminiProvider:
    def __init__(self, api_key: str | None = None, model: str | None = None, embed_model: str | None = None):
        key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        self.client = genai.Client(api_key=key)
        self.model = model or os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
        self.embed_model = embed_model or os.environ.get("GEMINI_EMBED_MODEL", "gemini-embedding-001")

    def extract(self, doc: RawDoc) -> Extraction:
        resp = self.client.models.generate_content(
            model=self.model,
            contents=EXTRACT_PROMPT.format(title=doc.title, text=doc.text),
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_json_schema=Extraction.model_json_schema(),
                temperature=0,
            ),
        )
        return Extraction.model_validate(json.loads(resp.text))

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> ChatReply:
        system = "\n".join(m["content"] for m in messages if m["role"] == "system") or None
        contents = []
        for m in messages:
            if m["role"] == "user":
                contents.append(types.Content(role="user", parts=[types.Part(text=m["content"])]))
            elif m["role"] == "assistant":
                parts = [types.Part(text=m["content"])] if m.get("content") else []
                parts += [types.Part(function_call=types.FunctionCall(name=c["name"], args=c.get("args", {})))
                          for c in m.get("tool_calls", [])]
                if parts:
                    contents.append(types.Content(role="model", parts=parts))
            elif m["role"] == "tool":
                contents.append(types.Content(role="user", parts=[types.Part(
                    function_response=types.FunctionResponse(name=m.get("name", "tool"),
                                                             response={"result": m["content"]}))]))
        decls = [types.FunctionDeclaration(name=t["name"], description=t.get("description", ""),
                                           parameters_json_schema=t.get("parameters", {"type": "object"}))
                 for t in tools or []]
        resp = self.client.models.generate_content(
            model=self.model, contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=system,
                tools=[types.Tool(function_declarations=decls)] if decls else None,
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True)))
        calls = [ToolCall(name=c.name, args=dict(c.args or {})) for c in (resp.function_calls or [])]
        text = ""
        try:
            text = resp.text or ""
        except Exception:
            pass
        return ChatReply(text=text, tool_calls=calls)

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), 100):
            r = self.client.models.embed_content(
                model=self.embed_model, contents=texts[i:i + 100],
                config=types.EmbedContentConfig(output_dimensionality=768))
            out += [list(e.values) for e in r.embeddings]
        return out
