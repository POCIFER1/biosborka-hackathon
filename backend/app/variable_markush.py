"""Finite CH/N AST generation from verified graph alignments and primary structures."""
from collections import defaultdict

from rdkit import Chem

from backend.app.markush_chemistry import Assembler, attachments, evaluate_scope
from backend.app.markush_engine import summarize_variant, verified_group_kinds
from backend.app.markush_support import build_support
from backend.app.markush_types import MarkushModel
from backend.app.match_structures import exact_graph


def generate_variable_markush(series, manifest, settings, checkpoint):
    issues, variants = [], []
    result = {"series_name": series["name"], "compound_ids": series["compound_ids"],
              "issues": issues, "variants": variants, "status": "REVIEW_REQUIRED"}
    scaffold = series.get("variable_scaffold", {})
    if scaffold.get("status") != "VERIFIED_OBSERVED":
        issues.append({"code": "NO_VERIFIED_VARIABLE_SCAFFOLD"})
        return result
    if settings.classes or settings.exclusions:
        # Rules for mixed atom/fragment domains need their own typed contract.
        issues.append({"code": "ATOM_GENERALIZATION_RULES_UNSUPPORTED"})
        return result
    ports = scaffold.get("group_ports")
    split = ports is not None
    core = Chem.MolFromMolBlock(scaffold["core_mol_block"], removeHs=False, sanitize=not split)
    if core is None:
        issues.append({"code": "INVALID_VARIABLE_CORE"})
        return result
    positions = {row["label"]: row["core_atom_index"] for row in scaffold["positions"]
                 if row["kind"] == "ATOM"}
    if not positions:
        issues.append({"code": "NO_VARIABLE_ATOM_POSITIONS"})
        return result
    query = Chem.RWMol(Chem.MolFromSmarts(Chem.MolToSmarts(core)))
    for atom in core.GetAtoms():
        if atom.GetAtomicNum() == 0:
            wildcard = Chem.AtomFromSmarts(f"[*:{atom.GetAtomMapNum()}]")
            query.ReplaceAtom(atom.GetIdx(), wildcard)
    for index in positions.values():
        query.ReplaceAtom(index, Chem.AtomFromSmarts("[cH,n]"))
    smarts = Chem.MolToSmarts(query)
    sites = attachments(core, split=split)
    if sites is None:
        issues.append({"code": "UNSUPPORTED_ATTACHMENT_SITES"})
        return result
    assembler = Assembler(core, smarts, ports, positions)
    targets = {row["compound_id"]: exact_graph(smiles=row["graph"])
               for row in manifest["compounds"] if row["compound_id"] in series["compound_ids"]}
    observed, assignments = defaultdict(list), []
    rows = scaffold["observed_assignments"]
    if (sorted(row["compound_id"] for row in rows) != sorted(series["compound_ids"])
            or set(targets) != set(series["compound_ids"])):
        issues.append({"code": "ATOM_TARGET_SCOPE_MISMATCH"})
        return result
    for row in rows:
        checkpoint()
        values = {**row.get("groups", {}), **row["values"]}
        if (not row["roundtrip_verified"] or set(row["values"]) != set(positions)
                or any(value not in {"aromatic_CH", "aromatic_N"}
                       for value in row["values"].values())):
            issues.append({"code": "UNVERIFIED_ATOM_ASSIGNMENT", "compound_id": row["compound_id"]})
            return result
        graph, _ = assembler.assemble(values)
        if graph is None or graph != targets[row["compound_id"]]:
            issues.append({"code": "MARKUSH_ROUNDTRIP_MISMATCH", "compound_id": row["compound_id"]})
            return result
        if values not in assignments:
            assignments.append(values)
            observed[graph].append(values)
    if len(assignments) > settings.enumeration_limit:
        issues.append({"code": "ATOM_OBSERVED_SCOPE_LIMIT"})
        return result
    definitions = {label: sorted({row[label] for row in assignments}) for label in assignments[0]}
    kinds = verified_group_kinds({key: value for key, value in definitions.items()
                                 if key not in positions}, ports) if split else None
    base = MarkushModel(
        level="A", source_core_smarts=smarts,
        mapped_core_smiles=Chem.MolToSmiles(core, allBondsExplicit=split),
        sites=sites, group_definitions=definitions, observed_combinations=assignments,
        exclusions=[], classes=[], rule_version=settings.rule_version,
        group_ports=ports, group_kinds=kinds or None,
        atom_positions=positions, core_mol_block=scaffold["core_mol_block"],
    )
    support = build_support(series, manifest, settings)
    scope = evaluate_scope(base, assembler, observed, settings.enumeration_limit, checkpoint)
    variants.append(summarize_variant(base, scope, targets, support, None))
    if not split or settings.expand_paired_groups:
        broad = base.model_copy(update={"level": "B",
                                      **({"paired_expansion": True} if split else {})})
        expanded = evaluate_scope(broad, assembler, observed, settings.enumeration_limit, checkpoint)
        if expanded.graphs.keys() - scope.graphs.keys():
            variants.append(summarize_variant(broad, expanded, targets, support, scope))
        else:
            issues.append({"code": "NO_DISTINCT_B" if expanded.complete else "B_EXPANSION_UNVERIFIED"})
    issues.append({"code": "NO_APPROVED_CLASS_RULES"})
    result["status"] = "CANDIDATES_READY"
    return result
