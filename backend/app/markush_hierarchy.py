"""Finite chemical scope proofs; observed coverage alone is never a proof."""
from collections import defaultdict

from backend.app.intake import digest
from backend.app.markush_chemistry import Assembler, attachments, evaluate_scope, model_core
from backend.app.markush_types import MAX_ENUMERATION, MarkushModel


def compare_formulas(child: MarkushModel, parent: MarkushModel, *, limit=MAX_ENUMERATION):
    proof = {"algorithm": "finite-graphs-v1", "child_hash": digest(child.model_dump(mode="json")),
             "parent_hash": digest(parent.model_dump(mode="json")), "limit": limit}
    spaces = []
    for model in (child, parent):
        split = model.group_ports is not None
        core = model_core(model)
        if core is None or attachments(core, split=split) != model.sites:
            return {"relation": "UNKNOWN", "proof": {**proof, "reason": "INVALID_CORE"}}
        if len(model.observed_combinations) > limit or limit <= 0:
            return {"relation": "UNKNOWN", "proof": {**proof, "reason": "LIMIT"}}
        assembler = Assembler(core, model.source_core_smarts, model.group_ports, model.atom_positions)
        observed = defaultdict(list)
        for assignment in model.observed_combinations:
            graph, issue = assembler.assemble(assignment)
            if graph is None:
                return {"relation": "UNKNOWN", "proof": {**proof, "reason": issue}}
            observed[graph].append(assignment)
        scope = evaluate_scope(model, assembler, observed, min(limit, MAX_ENUMERATION), lambda: None)
        if not scope.complete:
            return {"relation": "UNKNOWN", "proof": {**proof, "reason": "INCOMPLETE_SCOPE"}}
        spaces.append(set(scope.graphs))
    left, right = spaces
    relation = ("EQUIVALENT" if left == right else "SUBSET" if left < right
                else "SUPERSET" if left > right else "OVERLAP" if left & right else "DISJOINT")
    proof.update(child_size=len(left), parent_size=len(right),
                 child_only_witness=next(iter(sorted(left - right)), None),
                 parent_only_witness=next(iter(sorted(right - left)), None),
                 intersection_witness=next(iter(sorted(left & right)), None))
    return {"relation": relation, "proof_ref": digest(proof), "proof": proof}
