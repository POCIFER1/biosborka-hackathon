import re

from pydantic import Field

from backend.app.llm import LLMPort
from backend.app.patent_types import Language
from backend.app.parsing_types import Settings

PROMPT_VERSION = "patent-summary-prose-v1"
PROMPT = (
    "Suggest one neutral opening sentence for the SUMMARY of a patent draft. Use the language "
    "specified in the request. Refer to the disclosed compounds using the exact placeholder "
    "{formula_ref} once. Include no numbers, structures, activity, target, application, "
    "novelty or other scientific or legal assertion. Return JSON with a text field."
)


class CandidateProse(Settings):
    text: str = Field(min_length=1, max_length=500)


def summary_suggestion(llm: LLMPort, language: Language, formula_label: str) -> dict | None:
    for _ in range(2):
        try:
            raw = llm.extract(text=f"Language = {language}",
                              schema=CandidateProse.model_json_schema(), prompt_version=PROMPT_VERSION)
            text = CandidateProse.model_validate_json(raw).text.strip()
        except (OSError, ValueError, TypeError):
            continue
        remainder = text.replace("{formula_ref}", "")
        if (text.count("{formula_ref}") != 1 or not remainder.strip()
                or re.search(r"[{}<>\[\]\d\r\n]", remainder)):
            continue
        return {"block_id": "summary-intro", "text": text.replace("{formula_ref}", formula_label),
                "fact_ids": ["formula"], "status": "REVIEW_REQUIRED",
                "provider_version": llm.version, "prompt_version": PROMPT_VERSION}
    return None
