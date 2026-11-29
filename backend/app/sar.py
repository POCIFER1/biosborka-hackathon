from collections import defaultdict
from decimal import Decimal
from itertools import combinations

ASSAY_FIELDS = ("assay_id", "target", "endpoint", "method", "conditions")
ASSAY_CONTEXT = ("species", "cell_line", "protocol_ref", "protocol_description")
PAIR_LIMIT = 1000


def assay_context(fields: dict) -> dict:
    return {key: fields.get(key) for key in (*ASSAY_FIELDS, *ASSAY_CONTEXT)}


def present(value: object) -> bool:
    return (type(value) is int) or (isinstance(value, str) and bool(value.strip()))


def sar_for_series(series: dict, observations: dict[str, list[dict]]) -> dict:
    decomposed = {row["compound_id"]: row for row in series["r_group_matrix"]}
    matrix, gaps = [], []
    buckets = defaultdict(list)
    for compound_id in series["compound_ids"]:
        parts = decomposed.get(compound_id)
        groups = {label: data["smiles"] for label, data in parts["groups"].items()} if parts else None
        results = observations.get(compound_id, [])
        if not results:
            gaps.append({"compound_id": compound_id, "code": "NO_CONFIRMED_ACTIVITY"})
        for observation in results:
            measured = observation["measurement"] or {}
            row = {"compound_id": compound_id, "r_groups": groups,
                   "core": parts["core"]["smiles"] if parts else None, **observation}
            matrix.append(row)
            assay = observation["assay"]
            unit = measured.get("normalized_unit")
            if not all(present(assay.get(key)) for key in ASSAY_FIELDS):
                gaps.append({"compound_id": compound_id, "record_id": observation["record_id"],
                             "code": "INCOMPLETE_ASSAY_CONTEXT"})
                continue
            if not present(unit):
                gaps.append({"compound_id": compound_id, "record_id": observation["record_id"],
                             "code": "NO_NORMALIZED_MEASUREMENT_UNIT"})
                continue
            context = (
                *(assay.get(key) for key in (*ASSAY_FIELDS, *ASSAY_CONTEXT)),
                unit, observation["specificity"], observation["sample_form"],
            )
            buckets[context].append(row)
    return {"matrix": matrix, "gaps": gaps,
            "comparability_groups": [describe(rows) for rows in buckets.values()]}


def describe(rows: list[dict]) -> dict:
    seed = rows[0]
    by_compound = defaultdict(list)
    for row in rows:
        by_compound[row["compound_id"]].append(row)
    exact = []
    for records in by_compound.values():
        if len(records) == 1:
            row = records[0]
            if row["measurement"]["qualifier"] == "=" and row["r_groups"] is not None:
                exact.append(row)
    pairs, truncated = [], False
    for left, right in combinations(exact, 2):
        a, b = left["r_groups"], right["r_groups"]
        if left["core"] != right["core"] or a.keys() != b.keys():
            continue
        sites = [key for key in a if a[key] != b[key]]
        if len(sites) == 1:
            if len(pairs) == PAIR_LIMIT:
                truncated = True
                break
            pairs.append({"site": sites[0], "left_record_id": left["record_id"],
                          "right_record_id": right["record_id"]})
    values = [Decimal(row["measurement"]["normalized_value"]) for row in exact]
    if len(values) >= 2:
        stats = {"count": len(values), "min": str(min(values)), "max": str(max(values))}
    else:
        stats = None
    combinations_observed = defaultdict(list)
    for key, records in by_compound.items():
        groups = records[0]["r_groups"]
        if groups is not None:
            combinations_observed[(records[0]["core"], tuple(groups.items()))].append(key)
    return {
        "assay": seed["assay"], "unit": seed["measurement"]["normalized_unit"],
        "specificity": seed["specificity"], "sample_form": seed["sample_form"],
        "record_ids": [row["record_id"] for row in rows],
        "contrasts": pairs, "contrasts_truncated": truncated, "descriptive_statistics": stats,
        "observed_combinations": [
            {"core": core, "r_groups": dict(groups), "compound_ids": compounds}
            for (core, groups), compounds in combinations_observed.items()
        ],
    }
