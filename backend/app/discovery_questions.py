"""Stable source-bound questions and validated choices for interpretation plans."""
import json
import re
from hashlib import sha256

from backend.app.domain import Problem


def key(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def question_id(source_hash, code, locator):
    return key([source_hash, code, locator])


def option(option_id, label, **data):
    return {"id": option_id, "label": label, **data}


def validate_choice(question, answer, contexts):
    choices = {item["id"]: item for item in question.get("options", [])}
    choice = choices.get(answer["option_id"])
    if choice is None:
        raise Problem("INVALID_DISCOVERY_CHOICE", "Choose a proposed answer for this question", 422,
                      stage="source_discovery")
    citation = answer.get("citation")
    if choice.get("requires_citation") and not citation:
        raise Problem("DISCOVERY_CITATION_REQUIRED", "Select the source passage supporting this answer",
                      422, stage="source_discovery")
    if citation:
        context = next((c for c in contexts if c["id"] == citation["context_id"]), None)
        quote = citation["quote"]
        if context is None or not quote.strip() or quote not in context["excerpt"]:
            raise Problem("INVALID_DISCOVERY_CITATION", "Quote must match the pinned source passage",
                          422, stage="source_discovery")
        if choice.get("unit"):
            from backend.app.source_discovery import UNITS, UNCERTAIN_ORDER
            tokens = re.findall(r"[a-zA-Zа-яА-Яµμ]+", quote)
            mentioned_units = {UNITS[t.casefold()] for t in tokens if t.casefold() in UNITS}
            if (mentioned_units != {choice["unit"]}
                    or UNCERTAIN_ORDER.search(quote)):
                raise Problem("UNSUPPORTED_UNIT_CITATION", "Quote must explicitly support the selected unit",
                              422, stage="source_discovery")
    return choice
