"""Independent checks of claim references and finite structural narrowing."""
from graphlib import CycleError, TopologicalSorter

from backend.app.markush_engine import RDKitMarkushEngine
from backend.app.markush_hierarchy import compare_formulas
from backend.app.markush_types import MarkushModel


def claim_tree_issues(payload):
    issues, claims = [], payload.get("claims", [])
    by_id = {item["id"]: item for item in claims}
    if len(by_id) != len(claims) or [item["number"] for item in claims] != list(range(1, len(claims) + 1)):
        issues.append({"code": "CLAIM_NUMBERING_INVALID"})
    graph = TopologicalSorter()
    facts = payload["fact_map"]
    for claim in claims:
        refs = claim["fact_ids"]
        parents = claim["dependency_ids"]
        if set(refs) - facts.keys() or any(key not in by_id for key in parents):
            issues.append({"code": "CLAIM_REFERENCE_MISSING", "claim_id": claim["id"]})
            continue
        graph.add(claim["id"], *parents)
        own_models = [facts[key]["model"] for key in refs if "model" in facts[key]]
        if not own_models:
            issues.append({"code": "CLAIM_FORMULA_MISSING", "claim_id": claim["id"]})
            continue
        model = MarkushModel.model_validate(own_models[0])
        if any("CLAIMS" not in facts[key].get("permitted_uses", ["CLAIMS"])
               for key in refs if "model" in facts[key]):
            issues.append({"code": "CLAIM_FORMULA_NOT_PERMITTED", "claim_id": claim["id"]})
        for parent_id in parents:
            parent = by_id[parent_id]
            if parent["number"] >= claim["number"]:
                issues.append({"code": "CLAIM_FORWARD_DEPENDENCY", "claim_id": claim["id"]})
            parent_models = [facts[key]["model"] for key in parent["fact_ids"]
                             if key in facts and "model" in facts[key]]
            if parent_models and claim["kind"] == "MARKUSH":
                relation = compare_formulas(model, MarkushModel.model_validate(parent_models[0]))
                if relation["relation"] != "SUBSET":
                    issues.append({"code": "CLAIM_NARROWING_UNPROVEN", "claim_id": claim["id"],
                                   "relation": relation["relation"]})
            if parent_models and claim["kind"] == "SPECIES":
                parent_model = MarkushModel.model_validate(parent_models[0])
                if RDKitMarkushEngine().match(parent_model, claim["structure"]).status != "MATCH":
                    issues.append({"code": "CLAIM_SPECIES_OUTSIDE_PARENT", "claim_id": claim["id"]})
    try:
        graph.prepare()
    except CycleError:
        issues.append({"code": "CLAIM_DEPENDENCY_CYCLE"})
    return issues
