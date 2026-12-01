from collections import defaultdict
from decimal import Decimal

from backend.app.markush_types import MarkushSettings


def evidence_ids(rows: list[dict]) -> list[str]:
    return sorted({
        key for row in rows
        for key in [row.get("evidence_id"), row.get("sample_evidence_id"),
                    *row.get("review_evidence_ids", [])]
        if key
    })


def build_support(series: dict, manifest: dict, settings: MarkushSettings) -> dict:
    targets = set(series["compound_ids"])
    sar = series.get("sar", {})
    comparability = sar.get("comparability_groups", [])
    comparable_ids = {key for group in comparability for key in group["record_ids"]}
    synthesis = defaultdict(list)
    for link in manifest["links"]:
        if (link["relation"] == "SYNTHESIS_OF" and link["target_id"] in targets
                and link["status"] in {"CONFIRMED_ALGORITHMIC", "CONFIRMED_EXPERT"}):
            synthesis[link["target_id"]].append(link)

    rules = {(rule.assay_id, rule.endpoint, rule.unit): rule for rule in settings.activity_rules}
    source_map = {item["compound_id"]: item["sources"] for item in manifest["compounds"]}
    assay_gaps = defaultdict(list)
    for issue in sar.get("gaps", []):
        assay_gaps[issue["compound_id"]].append(issue)
    rows, all_evidence = [], set()
    for key in series["compound_ids"]:
        observations = manifest["observations"].get(key, [])
        comparable = []
        warnings = []
        for observation in observations:
            measured = observation.get("measurement") or {}
            if observation["record_id"] in comparable_ids and measured.get("normalized_value") is not None:
                comparable.append(observation["record_id"])
            assay = observation["assay"]
            rule = rules.get((
                str(assay.get("assay_id")), assay.get("endpoint"), measured.get("normalized_unit"),
            ))
            if (rule is None or observation["record_id"] not in comparable_ids
                    or measured.get("qualifier") != "=" or measured.get("normalized_value") is None):
                continue
            value = Decimal(measured["normalized_value"])
            weak = value >= rule.threshold if rule.weak_when == "at_or_above" else value <= rule.threshold
            if weak:
                warnings.append({"code": "WEAK_ACTIVITY", "record_id": observation["record_id"],
                                 "evidence_ids": evidence_ids([observation])})
        gaps = assay_gaps[key]
        if not synthesis[key]:
            gaps.append({"code": "NO_CONFIRMED_SYNTHESIS", "compound_id": key})
        if observations and not comparable:
            gaps.append({"code": "NO_COMPARABLE_ACTIVITY", "compound_id": key})
        refs = evidence_ids([*source_map.get(key, []), *synthesis[key], *observations])
        all_evidence.update(refs)
        rows.append({
            "compound_id": key, "structure_evidence_ids": evidence_ids(source_map.get(key, [])),
            "synthesis_refs": synthesis[key], "assay_results": observations,
            "comparable_record_ids": comparable, "evidence_ids": refs,
            "gaps": gaps, "warnings": warnings,
        })
    return {"compounds": rows, "comparability_groups": comparability,
            "activity_rules": [rule.model_dump(mode="json") for rule in settings.activity_rules],
            "evidence_ids": sorted(all_evidence)}
