"""Complete source disclosure for a review draft, without invented stage decisions."""
from base64 import b64encode
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile
import re

from docx import Document
from docx.oxml.ns import qn

from backend.app.parse_documents import document_blocks
from backend.app.parsing_types import Record
from backend.app.patent_docx import assemble_docx
from backend.app.markush_types import MarkushModel
from backend.app.observed_subfamilies import observed_subfamilies
from backend.app.document_translation import numbers, RUSSIAN


def source_sections(blob, source_name, heading_pattern=None, translations=None):
    """Retain every source occurrence; section context is not a reaction graph."""
    sections, current = [], {"compound_number": None, "items": []}
    sections.append(current)
    document = Document(BytesIO(blob))
    with ZipFile(BytesIO(blob)) as package:
        for locator, value in document_blocks(blob, ".docx", include_images=True):
            if isinstance(value, str):
                if heading_pattern and (heading := re.fullmatch(heading_pattern, value.strip(), re.I)):
                    current = {"compound_number": int(heading[1]), "items": []}
                    sections.append(current)
                if value.strip():
                    translated = (translations or {}).get(str(locator.get("paragraph")))
                    if translated and (RUSSIAN.search(translated) or numbers(value) != numbers(translated)):
                        raise ValueError("Unverified source translation")
                    current["items"].append({"kind": "text", "locator": locator,
                                             "text": translated or value, "original_text": value,
                                             "translation_status": "CANDIDATE" if translated else "ORIGINAL"})
            elif isinstance(value, Record):
                if value.kind != "document_image":
                    raise ValueError(f"Unresolved source object at {source_name}: {locator}")
                image = package.read(value.raw["package_path"])
                if sha256(image).hexdigest() != value.raw["sha256"]:
                    raise ValueError("Source image checksum mismatch")
                current["items"].append({"kind": "image", "locator": locator,
                                         "sha256": value.raw["sha256"],
                                         "image_png": b64encode(image).decode("ascii")})
    # Opening the source with python-docx also validates its package relationships.
    assert document.part is not None
    return [section for section in sections if section["items"]]


def full_source_payload(payload, source_blob, source_name, translations=None, *, heading_pattern=None):
    result = deepcopy(payload)
    root = payload["fact_map"]["formula"]
    model = MarkushModel.model_validate(root["model"])
    candidates = observed_subfamilies(model) if model.level == "A" and not model.atom_positions else []
    if candidates and model.level == "A":
        from backend.app.patent_formula_set import apply_formula_set
        from backend.app.patent_generation import depict
        members = [{"variant_id": "observed-root", "variant_hash": sha256(
            model.model_dump_json().encode()).hexdigest(), "model": root["model"],
                    "uses": ["DESCRIPTION", "CLAIMS"]}]
        members.extend({"variant_id": item["id"], "variant_hash": item["id"],
                        "model": item["model"].model_dump(mode="json"),
                        "uses": ["DESCRIPTION", "CLAIMS"]} for item in candidates)
        apply_formula_set(result, members, "en", lambda smiles, split=False: depict(smiles, split=split))
        for key, fact in result["fact_map"].items():
            if key.startswith("formula:"):
                fact.update(kind="candidate_markush", review_status="REVIEW_REQUIRED",
                            scope_basis="Exact observed subfamily; no new combinations")
        for section in result["sections"]:
            for block in section["blocks"]:
                if "text" in block:
                    block["text"] = block["text"].replace("Additional approved formulas:",
                                                          "Candidate observed subfamily formulas:")
        result["observed_subfamily_report"] = [
            {key: value for key, value in item.items() if key != "model"} for item in candidates]
    result["document_title"] = payload.get("document_title", "Patent application") + " — Review draft"
    sections = source_sections(source_blob, source_name, heading_pattern=heading_pattern, translations=translations)
    examples = next(section for section in result["sections"] if section["name"] == "EXAMPLES")
    by_number = {block["patent_number"]: block for block in examples["blocks"]
                 if block["kind"] == "compound"}
    grouped = {}
    for index, section in enumerate(sections, 1):
        number = section["compound_number"]
        if number is not None and number not in by_number:
            raise ValueError(f"Source compound {number} is outside the draft numbering map")
        grouped.setdefault(number, []).append({
            "id": f"source-disclosure-{index}", "kind": "source_disclosure", "fact_ids": [],
            "caption": (f"Complete source disclosure for Compound {number}" if number is not None
                        else "General source disclosure"),
            "source_name": source_name, "source_sha256": sha256(source_blob).hexdigest(),
            "review_status": "REVIEW_REQUIRED", "items": section["items"],
        })
    blocks = list(grouped.get(None, []))
    for block in examples["blocks"]:
        blocks.append(block)
        if block["kind"] == "compound":
            blocks.extend(grouped.get(block["patent_number"], []))
    examples["blocks"] = blocks
    result["sections"][0]["blocks"].insert(0, {
        "id": "review-disclosure-status", "kind": "prose", "fact_ids": [],
        "text": "REVIEW DRAFT. Complete source passages and schemes are reproduced in EXAMPLES. "
                "Original-language passages are retained where no verified English translation "
                "is available. Stage boundaries, intermediate links, chemical generalizations "
                "and claims require specialist review. This artifact has not received final approval.",
    })
    return result


def build_full_source_document(payload, source_blob, source_name, language="en", translation_cache=None,
                               *, heading_pattern=None):
    if translation_cache and translation_cache["sha256"] != sha256(source_blob).hexdigest():
        raise ValueError("Translation cache belongs to a different source")
    translations = translation_cache.get("paragraphs", {}) if translation_cache else {}
    result = full_source_payload(payload, source_blob, source_name, translations,
                                 heading_pattern=heading_pattern)
    blob = assemble_docx(result, language)
    expected = [item for section in source_sections(source_blob, source_name, heading_pattern=heading_pattern, translations=translations)
                for item in section["items"]]
    reopened = Document(BytesIO(blob))
    texts = Counter(paragraph.text for paragraph in reopened.paragraphs)
    required_texts = Counter(item["text"] for item in expected if item["kind"] == "text")
    actual_images = Counter()
    for image in reopened.element.body.iter(qn("a:blip")):
        actual_images[sha256(reopened.part.related_parts[image.get(qn("r:embed"))].blob).hexdigest()] += 1
    required_images = Counter(item["sha256"] for item in expected if item["kind"] == "image")
    if required_texts - texts or required_images - actual_images:
        raise ValueError("Full source disclosure was lost during DOCX assembly")
    report = {"status": "SOURCE_OBJECTS_PRESERVED_REVIEW_REQUIRED", "approved": False,
              "source_sha256": sha256(source_blob).hexdigest(),
              "source_text_occurrences": sum(required_texts.values()),
              "source_image_occurrences": sum(required_images.values()),
              "source_unique_images": len(required_images), "docx_sha256": sha256(blob).hexdigest(),
              "stage_ground_truth": "NOT_AVAILABLE", "translation_review": "REQUIRED",
              "translated_text_occurrences": sum(item.get("translation_status") == "CANDIDATE"
                                                  for item in expected),
              "formula_count": sum(item["kind"] == "formula" for section in result["sections"]
                                   for item in section["blocks"]),
              "claim_count": len(result["claims"]),
              "observed_subfamilies": result.get("observed_subfamily_report", []),
              "formula_models": {key: value["model"] for key, value in result["fact_map"].items()
                                 if key == "formula" or key.startswith("formula:")},
              "objects": [{key: value for key, value in item.items() if key != "image_png"}
                          for item in expected]}
    return blob, report


def append_source_documents(payload, sources, language="en", *, english=None):
    """Append intact originals to a candidate draft and verify every source occurrence."""
    result = deepcopy(payload)
    examples = next(section["blocks"] for section in result["sections"] if section["name"] == "EXAMPLES")
    expected, manifests, gaps = [], [], []
    gap_pattern = re.compile(
        r"не\s+(?:зафиксирован|отражен|запис|сохран|значится|соответств)|"
        r"не\s+сохрани|обрывается|ошибоч|скорее всего|потеряна", re.I)
    for number, (name, blob) in enumerate(sources, 1):
        items = [item for section in source_sections(blob, name) for item in section["items"]]
        expected.extend(items)
        examples.append({"id": f"complete-source-{number}", "kind": "source_disclosure",
                         "fact_ids": [], "caption": f"Source disclosure {number}",
                         "source_name": name, "source_sha256": sha256(blob).hexdigest(),
                         "review_status": "REVIEW_REQUIRED", "items": items})
        manifests.append({"source_name": name, "sha256": sha256(blob).hexdigest(),
                          "text_occurrences": sum(item["kind"] == "text" for item in items),
                          "image_occurrences": sum(item["kind"] == "image" for item in items)})
        for item in items:
            if item["kind"] == "text" and gap_pattern.search(item["text"]):
                gaps.append({"code": "SOURCE_DECLARED_GAP_OR_CONFLICT", "source_name": name,
                             "locator": item["locator"], "raw_excerpt": item["text"],
                             "status": "REVIEW_REQUIRED"})
    result["sections"][0]["blocks"].insert(0, {
        "id": "candidate-review-status", "kind": "prose", "fact_ids": [],
        "text": "REVIEW DRAFT. Chemical formulas and claims are candidates requiring expert "
                "approval. Original source passages, tables and schemes are retained in EXAMPLES "
                + ("with candidate English translations requiring specialist review. " if english else
                   "in their original language. ") + "No missing experimental conditions are inferred.",
    })
    content = assemble_docx(result, language, text_transform=english)
    reopened = Document(BytesIO(content))
    actual_text = Counter(paragraph.text for paragraph in reopened.paragraphs)
    required_text = Counter(english(item["text"]) if english else item["text"]
                            for item in expected if item["kind"] == "text")
    actual_images = Counter(sha256(reopened.part.related_parts[node.get(qn("r:embed"))].blob).hexdigest()
                            for node in reopened.element.body.iter(qn("a:blip")))
    required_images = Counter(item["sha256"] for item in expected if item["kind"] == "image")
    if required_text - actual_text or required_images - actual_images:
        raise ValueError("Source disclosure lost during review export")
    report = {"status": "SOURCE_OBJECTS_PRESERVED_REVIEW_REQUIRED", "approved": False,
              "sources": manifests, "source_text_occurrences": sum(required_text.values()),
              "source_image_occurrences": sum(required_images.values()),
              "source_unique_images": len(required_images), "source_gaps": gaps,
              "stage_ground_truth": "NOT_AVAILABLE", "docx_sha256": sha256(content).hexdigest()}
    return content, result, report
