"""Assemble approved finite formulas and narrowing claims from the same models."""
from backend.app.markush_hierarchy import compare_formulas
from backend.app.markush_types import MarkushModel


def apply_formula_set(payload, members, language, drawing):
    from backend.app.patent_generation import (
        CAPTIONS, block, definition_text, formula_definition, require_formula_depiction,
        formula_picture,
    )
    captions = CAPTIONS[language]
    models = [MarkushModel.model_validate(member["model"]) for member in members]
    sizes = [compare_formulas(model, model)["proof"]["child_size"] for model in models]
    order = sorted(range(len(models)), key=lambda index: (-sizes[index], index))
    sections = {section["name"]: section["blocks"] for section in payload["sections"]}
    detail = sections["DETAILED DESCRIPTION"]
    detail[:] = [item for item in detail if item["kind"] != "formula"]
    original = payload["fact_map"].pop("formula")
    claims, formula_ids, relations, claim_by_index = [], [], [], {}
    for position, index in enumerate(order, 1):
        model, member = models[index], members[index]
        require_formula_depiction(model)
        key = "formula" if position == 1 else f"formula:{position}"
        formula_ids.append(key)
        payload["fact_map"][key] = {**original, "model": member["model"],
                                   "variant_id": member["variant_id"],
                                   "variant_hash": member["variant_hash"],
                                   "permitted_uses": member["uses"]}
        label = ("I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X")[position - 1]
        definition = formula_definition(model, captions)
        definition["caption"] = captions["formula"].replace("(I)", f"({label})")
        text = definition_text(definition, captions)
        detail.insert(position, block(f"formula-definition-{position}", "formula", [key],
                      definition=definition, text=text,
                      image_png=formula_picture(model, drawing)))
        parent_number = None
        for previous_position, previous_index in enumerate(order[:position - 1], 1):
            relation = compare_formulas(model, models[previous_index])
            relations.append({"child_formula": key, "parent_formula": formula_ids[previous_position - 1],
                              **relation})
            if relation["relation"] == "SUBSET" and previous_index in claim_by_index:
                parent_number = claim_by_index[previous_index]
        if "CLAIMS" not in member["uses"]:
            continue
        claim_number = len(claims) + 1
        claim_by_index[index] = claim_number
        claim = {"id": f"claim-{claim_number}", "number": claim_number, "kind": "MARKUSH",
                 "dependency_ids": [f"claim-{parent_number}"] if parent_number else [],
                 "fact_ids": [key], "definition": definition,
                 "text": (f"The compound of claim {parent_number}, wherein the compound is of "
                          f"{definition['caption']}.\n{text}" if parent_number else
                          f"A compound of {definition['caption']}, as defined below.\n{text}")}
        if parent_number:
            claim["fact_ids"].append(claims[parent_number - 1]["fact_ids"][0])
        claims.append(claim)
    for item in payload["claims"][1:]:
        number = len(claims) + 1
        claims.append({**item, "id": f"claim-{number}", "number": number,
                       "fact_ids": [claims[0]["fact_ids"][0] if key == "formula" else key
                                    for key in item["fact_ids"]]})
    payload["claims"] = claims
    sections["CLAIMS"][:] = [block(item["id"], "claim", item["fact_ids"], claim_id=item["id"])
                             for item in claims]
    for name in ("SUMMARY", "DETAILED DESCRIPTION"):
        intro = sections[name][0]
        intro["fact_ids"] = formula_ids
        intro["allowed_fact_ids"] = formula_ids
        if len(formula_ids) > 1:
            intro["text"] += (" Additional approved formulas: " + ", ".join(
                ("I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X")[index - 1]
                for index in range(2, len(formula_ids) + 1)) + ".")
    payload["formula_relations"] = relations
