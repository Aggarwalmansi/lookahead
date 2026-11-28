"""JSON Schema export for LTF (written to ``docs/ltf/schema.json``)."""

from __future__ import annotations

import json
from typing import Any

from lookahead.ltf.schema import LTF_VERSION, Session


def ltf_json_schema() -> dict[str, Any]:
    """JSON Schema of one logical LTF session (header + steps + events).

    On disk, sessions are framed as JSONL records (see ``lookahead.ltf.io``):
    a ``session`` header record, then ``step`` and ``event`` records carrying
    ``session_id``.
    """
    schema = Session.model_json_schema(mode="serialization")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = f"https://github.com/Aggarwalmansi/lookahead/ltf/{LTF_VERSION}/schema.json"
    schema["title"] = f"Lookahead Trace Format v{LTF_VERSION} session"
    return schema


def ltf_json_schema_text() -> str:
    return json.dumps(ltf_json_schema(), indent=2, sort_keys=True) + "\n"
