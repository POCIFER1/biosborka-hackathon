from collections import defaultdict
from collections.abc import Callable

from rdkit import Chem, rdBase

from backend.app.markush_chemistry import (
    Assembler, EvaluatedScope, assignment_key, attachments, canonical_fragment, canonical_group,
    evaluate_scope, molecule,
)
from backend.app.markush_support import build_support
from backend.app.markush_types import (
    MAX_ENUMERATION, Assignment, AttachmentSite, CoverageDecision, Exclusion, GroupClass,
    MarkushModel, MarkushSettings, valid_group_ports,
)
from backend.app.match_structures import exact_graph


def checked_rules(
    settings: MarkushSettings, sites: dict[str, AttachmentSite],
    definitions: dict[str, list[str]], evidence: set[str],
) -> tuple[list[Exclusion], list[GroupClass], list[dict]]:
    exclusions, classes, issues = [], [], []
    for rule in settings.exclusions:
        groups = {
            label: canonical_fragment(fragment, label, sites[label]) if label in sites else None
            for label, fragment in rule.groups.items()
        }
        if None in groups.values() or not set(map(str, rule.approval.evidence_ids)) <= evidence:
            issues.append({"code": "INVALID_EXCLUSION", "sites": sorted(groups)})
        else:
            exclusions.append(rule.model_copy(update={"groups": groups}))
    for rule in settings.classes:
        site = sites.get(rule.site)
        with rdBase.BlockLogs():
            query = Chem.MolFromSmarts(rule.smarts)
        members = set()
        if site and query is not None and query.GetNumAtoms():
            for smiles in rule.members:
                fragment = canonical_fragment(smiles, rule.site, site)
                if fragment is None:
                    break
                mol = molecule(fragment)
                if (mol.GetNumAtoms() != query.GetNumAtoms()
                        or not mol.HasSubstructMatch(query, useChirality=True)):
                    break
                members.add(fragment)
            else:
                if (members.intersection(definitions[rule.site])
                        and set(map(str, rule.approval.evidence_ids)) <= evidence):
                    classes.append(rule.model_copy(update={"members": sorted(members)}))
                    continue
        issues.append({"code": "UNSUPPORTED_CLASS_RULE", "name": rule.name, "site": rule.site})
    return exclusions, classes, issues


def verified_combinations(
    series: dict, targets: dict[str, str | None], assembler: Assembler,
    core_smiles: str, sites: dict[str, AttachmentSite], checkpoint: Callable[[], None],
) -> tuple[dict[str, list[Assignment]], list[dict]]:
    by_graph = defaultdict(list)
    seen = set()
    issues = []
    for row in series["r_group_matrix"]:
        checkpoint()
        compound_id = row["compound_id"]
        if not row["roundtrip_verified"]:
            issues.append({"code": "UNVERIFIED_DECOMPOSITION", "compound_id": compound_id})
            continue
        row_core = molecule(row["core"]["smiles"], split=assembler.split)
        if row_core is None or Chem.MolToSmiles(row_core, allBondsExplicit=assembler.split) != core_smiles:
            issues.append({"code": "INCOMPATIBLE_FIXED_CORE", "compound_id": compound_id})
            continue
        if row["groups"].keys() != assembler.group_ports.keys():
            issues.append({"code": "INCOMPATIBLE_ATTACHMENT_SITES", "compound_id": compound_id})
            continue
        groups = {
            label: canonical_group(row["groups"][label]["smiles"],
                                   {port: sites[port] for port in ports}, split=assembler.split)
            for label, ports in assembler.group_ports.items()
        }
        if None in groups.values():
            issues.append({"code": "UNSUPPORTED_SUBSTITUENT", "compound_id": compound_id})
            continue
        signature = assignment_key(groups)
        graph, reason = assembler.assemble(groups)
        if graph is None or graph != targets.get(compound_id):
            issues.append({"code": "MARKUSH_ROUNDTRIP_MISMATCH", "compound_id": compound_id,
                           "reason": reason})
        elif signature not in seen:
            by_graph[graph].append(groups)
            seen.add(signature)
    return by_graph, issues


def summarize_variant(
    model: MarkushModel, scope: EvaluatedScope, targets: dict[str, str | None],
    support: dict, previous: EvaluatedScope | None,
) -> dict:
    coverage, structure_issues = [], []
    for item in support["compounds"]:
        key = item["compound_id"]
        decision = scope.match(targets[key])
        coverage.append({"compound_id": key, "status": decision.status,
                         "matching_combinations": decision.matching_combinations,
                         "evidence_ids": item["structure_evidence_ids"]})
        if decision.status != "MATCH":
            structure_issues.append({"code": f"COVERAGE_{decision.status}", "compound_id": key})
    target_graphs = set(targets.values())
    new_graphs = [graph for graph in scope.graphs if graph not in target_graphs]
    gained = [key for key, graph in targets.items()
              if graph in scope.graphs and previous is not None and graph not in previous.graphs]
    lost = [key for key, graph in targets.items()
            if previous is not None and graph in previous.graphs and graph not in scope.graphs]
    reasons = {
        "A": "Joint combinations verified against the confirmed structures.",
        "B": "Valid new combinations of individually observed substituents.",
        "C": "Additional structures admitted by explicit expert class rules.",
    }
    risks = [*structure_issues]
    if new_graphs:
        risks.append({"code": "UNOBSERVED_COMBINATIONS"})
    if not scope.complete:
        risks.append({"code": "SPACE_NOT_EXHAUSTIVELY_EVALUATED"})
    return {
        "level": model.level, "status": "PENDING_REVIEW",
        "model": model.model_dump(mode="json", exclude_none=True),
        "rationale": reasons[model.level], "coverage": coverage, "issues": risks,
        "full_target_coverage": not structure_issues,
        "comparison": {
            "newly_covered_compound_ids": gained, "lost_compound_ids": lost,
            "verified_additional_structures": (
                len(scope.graphs.keys() - previous.graphs.keys()) if previous is not None else 0
            ),
        },
        "space": scope.summary(),
        "support": {
            **support,
            "observed_structures": len(scope.graphs.keys() & target_graphs),
            "verified_unobserved_structures": len(new_graphs),
            "unobserved_examples": [
                {"graph": graph, "groups": scope.graphs[graph][0], "status": "HYPOTHESIS"}
                for graph in new_graphs[:20]
            ],
        },
    }


class RDKitMarkushEngine:
    version = rdBase.rdkitVersion

    def match(
        self, model: MarkushModel, compound_graph: str, *, limit: int = MAX_ENUMERATION,
    ) -> CoverageDecision:
        split = model.group_ports is not None
        budget = max(1, min(limit, MAX_ENUMERATION))
        if split and (model.level != "A" or not valid_group_ports(model.group_ports, model.sites)
                      or len(model.observed_combinations) > budget):
            return CoverageDecision("UNKNOWN", [])
        core = molecule(model.mapped_core_smiles, split=split)
        target = molecule(compound_graph)
        if core is None or attachments(core, split=split) != model.sites or target is None:
            return CoverageDecision("UNKNOWN", [])
        if any(atom.GetAtomicNum() == 0 for atom in target.GetAtoms()):
            return CoverageDecision("UNKNOWN", [])
        assembler = Assembler(core, model.source_core_smarts, model.group_ports)
        observed = defaultdict(list)
        for groups in model.observed_combinations:
            graph, _ = assembler.assemble(groups)
            if graph is None:
                return CoverageDecision("UNKNOWN", [])
            observed[graph].append(groups)
        scope = evaluate_scope(model, assembler, observed, budget, lambda: None)
        return scope.match(exact_graph(smiles=compound_graph))

    def generate(self, series: dict, manifest: dict, settings: MarkushSettings,
                 checkpoint: Callable[[], None]) -> dict:
        issues = list(series["warnings"])
        variants = []
        result = {"series_name": series["name"], "compound_ids": series["compound_ids"],
                  "issues": issues, "variants": variants, "status": "REVIEW_REQUIRED"}
        cores = [core for core in series["cores"]
                 if core["status"] in {"VERIFIED_DECOMPOSITION", "REVIEW_REQUIRED"}]
        if "selected_core_id" in series:
            cores = [core for core in cores if core["core_id"] == series["selected_core_id"]]
        rows = [row for row in series["r_group_matrix"] if row["roundtrip_verified"]]
        if len(cores) != 1 or not rows:
            issues.append({"code": "NO_SUPPORTED_CORE"})
            return result
        split = any(row.get("has_two_point_fragments") for row in rows)
        if split and (settings.classes or settings.exclusions):
            issues.append({"code": "MULTIPOINT_RULES_UNSUPPORTED"})
            return result

        core = molecule(rows[0]["core"]["smiles"], split=split)
        if core is None:
            issues.append({"code": "INVALID_FIXED_CORE"})
            return result
        core_smiles = Chem.MolToSmiles(core, allBondsExplicit=split)
        core = molecule(core_smiles, split=split)
        sites = attachments(core, split=split) if core is not None else None
        if sites is None:
            issues.append({"code": "UNSUPPORTED_ATTACHMENT_SITES"})
            return result
        group_ports = None
        if split:
            group_ports = {key: key.split("+") for key in rows[0]["groups"]}
            if not valid_group_ports(group_ports, sites):
                issues.append({"code": "INCOMPATIBLE_ATTACHMENT_SITES"})
                return result
        assembler = Assembler(core, cores[0]["smarts"], group_ports)
        targets = dict.fromkeys(series["compound_ids"])
        for row in manifest["compounds"]:
            key = row["compound_id"]
            if key in targets and row.get("graph"):
                mol = molecule(row["graph"])
                if mol is not None and all(atom.GetAtomicNum() for atom in mol.GetAtoms()):
                    targets[key] = exact_graph(smiles=row["graph"])
        observed, rejected = verified_combinations(
            series, targets, assembler, core_smiles, sites, checkpoint,
        )
        issues.extend(rejected)
        if not observed:
            issues.append({"code": "NO_VERIFIED_OBSERVED_COMBINATIONS"})
            return result
        if any(issue["code"] == "INCOMPATIBLE_FIXED_CORE" for issue in rejected):
            return result

        assignments = [groups for group in observed.values() for groups in group]
        if split and (rejected or set(observed) != set(targets.values())):
            issues.append({"code": "MULTIPOINT_OBSERVED_SCOPE_INCOMPLETE"})
            return result
        if split and len(assignments) > settings.enumeration_limit:
            issues.append({"code": "MULTIPOINT_OBSERVED_SCOPE_LIMIT"})
            return result
        definitions = {label: sorted({groups[label] for groups in assignments})
                       for label in assembler.group_ports}
        support = build_support(series, manifest, settings)
        exclusions, classes, rule_issues = checked_rules(
            settings, sites, definitions, set(support["evidence_ids"]),
        )
        issues.extend(rule_issues)
        if any(issue["code"] == "INVALID_EXCLUSION" for issue in rule_issues):
            return result

        base = MarkushModel(
            level="A", source_core_smarts=cores[0]["smarts"], mapped_core_smiles=core_smiles,
            sites=sites, group_definitions=definitions, observed_combinations=assignments,
            exclusions=exclusions, classes=[], rule_version=settings.rule_version,
            group_ports=group_ports,
        )
        scope = evaluate_scope(base, assembler, observed, settings.enumeration_limit, checkpoint)
        if not scope.graphs:
            issues.append({"code": "EXCLUSIONS_REMOVE_ALL_OBSERVED_COMBINATIONS"})
            return result
        variants.append(summarize_variant(base, scope, targets, support, None))
        if split:
            issues.append({"code": "MULTIPOINT_EXPANSION_UNSUPPORTED"})
            result["status"] = "CANDIDATES_READY"
            return result

        recombined = base.model_copy(update={"level": "B"})
        broad = evaluate_scope(recombined, assembler, observed, settings.enumeration_limit, checkpoint)
        if broad.graphs.keys() - scope.graphs.keys():
            variants.append(summarize_variant(recombined, broad, targets, support, scope))
        else:
            issues.append({
                "code": "NO_DISTINCT_B" if broad.complete else "B_EXPANSION_UNVERIFIED",
                "space": broad.summary(),
            })
        if not settings.classes:
            issues.append({"code": "NO_APPROVED_CLASS_RULES"})
        elif len(classes) == len(settings.classes) and broad.complete:
            expanded = {label: set(groups) for label, groups in definitions.items()}
            for rule in classes:
                expanded[rule.site].update(rule.members)
            generalized = base.model_copy(update={
                "level": "C", "classes": classes,
                "group_definitions": {label: sorted(groups) for label, groups in expanded.items()},
            })
            wider = evaluate_scope(generalized, assembler, observed, settings.enumeration_limit,
                                   checkpoint)
            if wider.graphs.keys() - broad.graphs.keys():
                variants.append(summarize_variant(generalized, wider, targets, support, broad))
            else:
                issues.append({
                    "code": "NO_DISTINCT_C" if wider.complete else "C_EXPANSION_UNVERIFIED",
                    "space": wider.summary(),
                })
        elif not broad.complete:
            issues.append({"code": "C_BASELINE_UNVERIFIED"})

        if not any(variant["full_target_coverage"] for variant in variants):
            issues.append({"code": "NO_VARIANT_COVERS_TARGET_SERIES"})
        else:
            result["status"] = "CANDIDATES_READY"
        return result
