"""Render verified extracted passages as unapproved candidates in review drafts."""
from base64 import b64encode
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile


def append_extraction_candidates(payload, records, sources):
    result = deepcopy(payload)
    blocks = next(section["blocks"] for section in result["sections"] if section["name"] == "EXAMPLES")
    counts = {}
    for record in records:
        kind = record.record_type
        if kind not in {"synthesis_stage", "assay", "characterization"}:
            continue
        if kind != "synthesis_stage" and not record.raw_payload.get("candidate_origin"):
            continue
        identifier = str(record.id)
        if f"synthesis:{identifier}" in result["fact_map"]:
            continue
        name, blob = sources[str(record.source_file_id)]
        raw = record.raw_payload
        refs = (raw.get("fragments", []) + raw.get("characterization", []) if kind == "synthesis_stage"
                else [span for key, spans in raw.get("quote_spans", {}).items()
                      if key in {"protocol_description", "analytical_text"} for span in spans])
        if not refs:
            continue
        fact_id = f"candidate:{identifier}"
        result["fact_map"][fact_id] = {"kind": f"candidate_{kind}", "approved": False,
            "record_id": identifier, "evidence_ids": [str(record.evidence_id)],
            "source_file_id": str(record.source_file_id), "raw": raw}
        items = [{"kind": "text", "text": ref["text"], "locator": ref["locator"]} for ref in refs]
        if name.lower().endswith(".docx") and raw.get("schemes"):
            with ZipFile(BytesIO(blob)) as package:
                for scheme in raw["schemes"]:
                    image = package.read(scheme["package_path"])
                    if sha256(image).hexdigest() != scheme["sha256"]:
                        raise ValueError("Candidate scheme checksum mismatch")
                    items.append({"kind": "image", "locator": scheme["locator"],
                                  "sha256": scheme["sha256"], "image_png": b64encode(image).decode()})
        blocks.append({"id": fact_id, "kind": "source_disclosure", "fact_ids": [fact_id],
                       "source_name": name, "source_sha256": sha256(blob).hexdigest(),
                       "caption": f"EXTRACTED CANDIDATE — {kind} — REVIEW REQUIRED",
                       "review_status": "REVIEW_REQUIRED", "items": items})
        counts[kind] = counts.get(kind, 0) + 1
    return result, counts
