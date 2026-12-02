from base64 import b64encode
from collections import defaultdict
from collections.abc import Callable

from rdkit import Chem, rdBase
from rdkit.Chem import rdDepictor
from rdkit.Chem.Draw import rdMolDraw2D

from backend.app.activity_categories import classify
from backend.app.domain import Problem
from backend.app.knowledge_types import ContextBundle
from backend.app.markush_support import evidence_ids
from backend.app.markush_types import MarkushModel
from backend.app.patent_types import STAGE, DraftRequest

CAPTIONS = {
    "en": {"summary": "The disclosure concerns compounds of Formula (I).",
           "description": "Formula (I) defines the following family of compounds.",
           "examples": "The following examples describe individual compounds.",
           "formula": "Formula (I)", "compound": "Compound",
           "markush": "A compound of Formula (I), as defined below.",
           "species": "The compound of claim {parent}, wherein the compound is Compound {number}, "
                      "having the structure identified by {structure}.",
           "observed": "Only the listed joint combinations are admitted, subject to the exclusions.",
           "combined": "The listed substituents may be combined subject to the exclusions and "
                       "stereochemical constraints shown below.",
           "stereo": "Retain the stereochemistry of the core and substituents. Combinations "
                     "with unassigned stereochemistry are limited to observed structures.",
           "site": "{site} is connected by a {bond} bond and is selected from {members}.",
           "paired": "The {kind} fragment {site} attaches at {ports}, in that order, "
                     "and is selected from {members}.",
           "paired_table": "The {kind} fragment {site} attaches at {ports}, in that order. "
                           "Its observed alternatives are listed in the table below.",
           "ring": "ring", "linker": "linker", "paired_group": "two-port",
           "permitted": "Joint combinations", "excluded": "Excluded combinations",
           "stereo_reference": "Observed combinations for the stereochemical rule",
           "bio": "Biological evaluation", "result": "Experimental results"},
    "ru": {"summary": "Описано семейство соединений формулы (I).",
           "description": "Формула (I) определяет следующее семейство соединений.",
           "examples": "В следующих примерах описаны отдельные соединения.",
           "formula": "Формула (I)", "compound": "Соединение",
           "markush": "Соединение формулы (I), определённой ниже.",
           "species": "Соединение по пункту {parent}, представляющее собой соединение {number} "
                      "со структурой {structure}.",
           "observed": "Допустимы только перечисленные сочетания с учётом исключений.",
           "combined": "Перечисленные заместители могут сочетаться с учётом приведённых ниже "
                       "исключений и стереохимических ограничений.",
           "stereo": "Стереохимия ядра и заместителей сохраняется. Сочетания с неопределённой "
                     "стереохимией ограничены наблюдавшимися структурами.",
           "site": "Заместитель {site} присоединён связью типа {bond} и выбран из {members}.",
           "paired": "Фрагмент {site} ({kind}) присоединён к портам {ports} в указанном порядке "
                     "и выбран из {members}.",
           "paired_table": "Фрагмент {site} ({kind}) присоединён к портам {ports} в указанном "
                           "порядке. Наблюдавшиеся альтернативы приведены в таблице ниже.",
           "ring": "кольцевой", "linker": "линкер", "paired_group": "двухточечный",
           "permitted": "Совместные сочетания", "excluded": "Исключённые сочетания",
           "stereo_reference": "Наблюдавшиеся сочетания для правила стереохимии",
           "bio": "Биологическая оценка", "result": "Экспериментальные результаты"},
}
CONFIRMED = {"CONFIRMED_ALGORITHMIC", "CONFIRMED_EXPERT"}
MATCH_FIELDS = {"id", "compound_id", "product_id", "series", "identifier", "reference",
                "sample_id", "smiles"}


def selected_synthesis(manifest: dict, compound_ids: set[str]) -> list[dict]:
    def source_order(link: dict):
        stage = link.get("synthesis_stage")
        if stage:
            position = stage.get("source_order")
            if position is None:
                locator = stage["heading"]["locator"]
                position = locator.get("paragraph", locator.get("page", locator.get("line", 0)))
            return (1, link["source_file_id"], position)
        return (0, link["record_id"], 0)

    return sorted((link for link in manifest["links"]
                   if link["relation"] == "SYNTHESIS_OF" and link["status"] in CONFIRMED
                   and link["target_id"] in compound_ids), key=source_order)


def depict(smiles: str, *, split: bool = False, mol_block=None, atom_labels=None) -> str:
    with rdBase.BlockLogs():
        mol = (Chem.MolFromMolBlock(mol_block, sanitize=not split, removeHs=False) if mol_block
               else Chem.MolFromSmiles(smiles, sanitize=not split))
    if mol is None or not mol.GetNumAtoms():
        raise Problem("DRAFT_INVALID_STRUCTURE", "Cannot depict the pinned structure", 409,
                      stage=STAGE)
    drawer = rdMolDraw2D.MolDraw2DCairo(380, 260)
    options = drawer.drawOptions()
    options.useBWAtomPalette()
    for label, index in (atom_labels or {}).items():
        options.atomLabels[index] = label
    try:
        with rdBase.BlockLogs():
            if split:
                mol.UpdatePropertyCache(strict=False)
                Chem.GetSymmSSSR(mol)
            rdDepictor.Compute2DCoords(mol, canonOrient=True, forceRDKit=True)
            if split:
                mol = rdMolDraw2D.PrepareMolForDrawing(mol, kekulize=False)
                options.prepareMolsBeforeDrawing = False
                for atom in mol.GetAtoms():
                    if atom.GetAtomicNum() == 0:
                        options.atomLabels[atom.GetIdx()] = f"R{atom.GetAtomMapNum()}"
            drawer.DrawMolecule(mol)
    except (ValueError, RuntimeError) as exc:
        raise Problem("DRAFT_INVALID_STRUCTURE", "Cannot depict the pinned structure", 409,
                      stage=STAGE) from exc
    drawer.FinishDrawing()
    return b64encode(drawer.GetDrawingText()).decode("ascii")


def formula_picture(model, drawing):
    kwargs = ({"mol_block": model.core_mol_block, "atom_labels": model.atom_positions}
              if model.atom_positions else {})
    return drawing(model.mapped_core_smiles, split=model.group_ports is not None, **kwargs)


def block(key: str, kind: str, refs: list[str], **content) -> dict:
    return {"id": key, "kind": kind, "fact_ids": refs, **content}


def prose(key: str, refs: list[str], text: str) -> dict:
    return block(key, "prose", refs, text=text, editable=True, allowed_fact_ids=refs)


def formula_definition(model: MarkushModel, captions: dict) -> dict:
    return {
        "caption": captions["formula"], "core_smarts": model.source_core_smarts,
        "core_smiles": model.mapped_core_smiles, "sites": model.model_dump(mode="json")["sites"],
        "groups": model.group_definitions,
        **({"atom_positions": model.atom_positions} if model.atom_positions else {}),
        "classes": [{"name": item.name, "site": item.site, "smarts": item.smarts,
                     "members": item.members} for item in model.classes],
        "permitted_combinations": model.observed_combinations if model.level == "A" else None,
        "exclusions": [item.groups for item in model.exclusions],
        "combination_rule": captions["observed" if model.level == "A" else "combined"],
        "stereo_policy": model.stereo_policy, "stereo_description": captions["stereo"],
        "stereo_reference_combinations": model.observed_combinations,
        **({"group_ports": model.group_ports} if model.group_ports is not None else {}),
        **({"group_kinds": model.group_kinds} if model.group_kinds is not None else {}),
    }


def definition_text(definition: dict, captions: dict, *, list_permitted: bool = True) -> str:
    lines = [f"{definition['caption']} ({definition['core_smiles']})."]
    for label in definition.get("atom_positions", {}):
        members = definition["groups"][label]
        values = ", ".join({"aromatic_CH": "aromatic CH", "aromatic_N": "aromatic N"}[item]
                           for item in members)
        lines.append(f"{label}: {values}.")
    group_ports = definition.get("group_ports")
    group_order = group_ports if group_ports is not None else definition["sites"]
    for group in group_order:
        members = definition["groups"][group]
        ports = group_ports[group] if group_ports is not None else [group]
        if len(ports) == 1:
            lines.append(captions["site"].format(site=group, bond=definition["sites"][group]["bond"],
                                                 members=", ".join(members)))
        else:
            kind = (definition.get("group_kinds") or {}).get(group)
            lines.append(captions["paired" if list_permitted else "paired_table"].format(
                site=group, kind=captions[kind.lower() if kind else "paired_group"],
                ports=", ".join(f"{port} ({definition['sites'][port]['bond']})" for port in ports),
                members=", ".join(members),
            ))
    lines.append(definition["combination_rule"])
    for field, label in (("permitted_combinations", "permitted"), ("exclusions", "excluded")):
        if field == "permitted_combinations" and not list_permitted:
            continue
        if combinations := definition[field]:
            lines.append(f"{captions[label]} ({format_combinations(combinations)}).")
    lines.append(definition["stereo_description"])
    if definition["permitted_combinations"] is None:
        combinations = format_combinations(definition["stereo_reference_combinations"])
        lines.append(f"{captions['stereo_reference']} ({combinations}).")
    return "\n".join(lines)


def format_combinations(combinations: list[dict]) -> str:
    return " | ".join(", ".join(f"{site}={fragment}" for site, fragment in sorted(row.items()))
                      for row in combinations)


def require_formula_depiction(model: MarkushModel) -> None:
    if model.group_ports is not None and model.group_kinds is None:
        raise Problem("DRAFT_MULTIPOINT_DEPICTION_UNSUPPORTED",
                      "Two-point formulas require a verified structural depiction for DOCX.",
                      409, stage=STAGE)


def build_draft(
    model: MarkushModel, approved_ids: tuple[str, ...], approval_id: str,
    manifest: dict, approved_coverage: list[dict], sources: dict, synthesis_records: dict,
    settings: DraftRequest, contexts: dict[str, ContextBundle], checkpoint: Callable[[], None],
    formula_members: tuple[dict, ...] = (), artifact_cache=None,
) -> dict:
    require_formula_depiction(model)
    captions = CAPTIONS[settings.language]
    ordered = (list(map(str, settings.compound_order)) if settings.compound_order
               else sorted(approved_ids))
    numbers = {key: number for number, key in enumerate(ordered, 1)}
    structures = {item["compound_id"]: item for item in manifest["compounds"]}
    covered = {row["compound_id"] for row in approved_coverage if row["status"] == "MATCH"}
    if (not ordered or len(numbers) != len(ordered) or set(ordered) != set(approved_ids)
            or set(ordered) - (structures.keys() & covered)):
        raise Problem("DRAFT_INVALID_SERIES", "Approved coverage does not match the pinned series",
                      409, stage=STAGE)

    facts, issues, examples, biological = {}, [], [], []
    used_evidence = set()

    def fact(key: str, kind: str, refs: list[str], **data) -> str:
        if not refs or set(refs) - sources.keys():
            raise Problem("DRAFT_MISSING_EVIDENCE", "A draft fact lacks pinned evidence", 409,
                          stage=STAGE)
        facts[key] = {"kind": kind, "evidence_ids": refs, **data}
        used_evidence.update(refs)
        return key

    structure_refs = evidence_ids([ref for key in ordered for ref in structures[key]["sources"]])
    rule_refs = [str(key) for rule in [*model.classes, *model.exclusions]
                 for key in rule.approval.evidence_ids]
    for member in formula_members:
        member_model = MarkushModel.model_validate(member["model"])
        rule_refs.extend(str(key) for rule in [*member_model.classes, *member_model.exclusions]
                         for key in rule.approval.evidence_ids)
    formula_key = fact("formula", "approved_markush", sorted(set(structure_refs + rule_refs)),
                       approval_id=approval_id, model=model.model_dump(mode="json", exclude_none=True))
    definition = formula_definition(model, captions)
    formula_text = definition_text(definition, captions)
    claims = [{"id": "claim-1", "number": 1, "kind": "MARKUSH", "dependency_ids": [],
               "fact_ids": [formula_key], "text": f"{captions['markush']}\n{formula_text}",
               "definition": definition}]
    summary = [prose("summary-intro", [formula_key], captions["summary"])]
    def drawing(smiles, split=False, **kwargs):
        if artifact_cache is None:
            return depict(smiles, split=split, **kwargs)
        from backend.app.intake import digest
        context = {"smiles": smiles, "split": split, **kwargs}
        key = "image:" + digest(context)
        return artifact_cache(key, {**context, "rdkit": rdBase.rdkitVersion},
                              lambda: {"png": depict(smiles, split=split, **kwargs)})["png"]

    detail = [prose("description-intro", [formula_key], captions["description"]),
              block("formula-definition", "formula", [formula_key], definition=definition,
                    text=formula_text, image_png=formula_picture(model, drawing))]

    profiles = {(p.assay_id, p.endpoint, p.unit): p for p in settings.activity_profiles}
    synthesis = defaultdict(list)
    for link in selected_synthesis(manifest, set(ordered)):
        record_id = link["record_id"]
        fields = synthesis_records[record_id]
        if fields := {key: value for key, value in fields.items()
                      if key not in MATCH_FIELDS and value is not None and value != ""}:
            ref = fact(f"synthesis:{record_id}", "synthesis", evidence_ids([link]),
                       record_id=record_id, compound_id=link["target_id"], fields=fields)
            synthesis[link["target_id"]].append(ref)

    compound_refs = []
    for key in ordered:
        checkpoint()
        number, structure = numbers[key], structures[key]
        smiles = structure["graph"]
        ref = fact(f"structure:{key}", "structure", evidence_ids(structure["sources"]),
                   compound_id=key, patent_number=number, smiles=smiles)
        compound_refs.append(ref)
        examples.append(block(f"example:{key}", "compound", [ref, *synthesis[key]],
                              compound_id=key, patent_number=number, smiles=smiles,
                              caption=f"{captions['compound']} {number}", image_png=drawing(smiles),
                              records=[facts[item]["fields"] for item in synthesis[key]]))
        claims.append({"id": f"claim-{number + 1}", "number": number + 1, "kind": "SPECIES",
                       "dependency_ids": ["claim-1"], "fact_ids": [formula_key, ref],
                       "compound_id": key, "patent_number": number, "structure": smiles,
                       "text": captions["species"].format(parent=1, number=number, structure=smiles)})
        if not synthesis[key]:
            issues.append({"code": "NO_CONFIRMED_SYNTHESIS", "compound_id": key})
        observations = manifest["observations"].get(key, [])
        if not observations:
            issues.append({"code": "NO_CONFIRMED_ACTIVITY", "compound_id": key})
        for item in sorted(observations, key=lambda row: row["record_id"]):
            result = {**item, "patent_number": number, "compound_id": key,
                      "category": classify(item, profiles)}
            result_ref = fact(f"activity:{item['record_id']}", "assay_result", evidence_ids([item]),
                              observation=result)
            biological.append({"fact_id": result_ref, **result})

    summary.append(block("summary-compounds", "compound_index", compound_refs,
                         patent_numbers=list(numbers.values())))
    detail.append(block("description-compounds", "compound_index", compound_refs,
                        patent_numbers=list(numbers.values())))
    if biological:
        refs = [item["fact_id"] for item in biological]
        evaluations = [assay for assay in (item["assay"] for item in biological) if assay.get("endpoint")]
        if evaluations:
            summary.append(block("summary-assays", "assay_context", [item["fact_id"] for item
                                 in biological if item["assay"].get("endpoint")],
                                 caption=captions["bio"], assays=unique_assays(evaluations)))
        protocols = [item for item in biological if item["assay"].get("protocol_description")]
        if protocols:
            examples.append(block("example-assay-protocols", "assay_protocols",
                                  [item["fact_id"] for item in protocols],
                                  caption=captions["bio"],
                                  assays=unique_assays([item["assay"] for item in protocols])))
        examples.append(block("activity-table", "activity_table", refs,
                              caption=captions["result"], rows=biological))
    issues.append({"code": "NO_APPROVED_USE_CLAIM"})
    examples.insert(0, prose("examples-intro", compound_refs, captions["examples"]))

    sections = []
    drafting_references = []
    reference_ids = {str(run_id) for run_id in settings.drafting_context_ids}
    for name, context in contexts.items():
        if name in reference_ids:
            drafting_references.append({
                "context_run_id": str(context.run_id),
                "corpus": context.corpus.model_dump(mode="json"),
                "citations": [citation.model_dump(mode="json") for citation in context.citations],
            })
            continue
        excerpts = []
        for citation in context.citations:
            key = f"external:{context.run_id}:{citation.fragment_id}:{citation.start}"
            value = citation.model_dump(mode="json")
            facts[key] = {"kind": "external_quote", "context_run_id": str(context.run_id),
                          "corpus": context.corpus.model_dump(mode="json"), "citation": value}
            excerpts.append(block(f"{name}:{key}", "external_quote", [key], citation=value))
        sections.append({"name": name, "blocks": excerpts})
    sections.extend([
        {"name": "SUMMARY", "blocks": summary},
        {"name": "DETAILED DESCRIPTION", "blocks": detail},
        {"name": "EXAMPLES", "blocks": examples},
        {"name": "CLAIMS", "blocks": [block(claim["id"], "claim", claim["fact_ids"],
                                           claim_id=claim["id"]) for claim in claims]},
    ])
    if settings.include_abstract:
        abstract = (f"This disclosure relates to compounds of Formula (I). "
                    f"It provides {len(numbers)} individual compounds and identifies the "
                    "permitted combinations of substituents in Formula (I)."
                    if settings.language == "en" else
                    f"Раскрыты соединения формулы (I). Описаны {len(numbers)} отдельных "
                    "соединений и допустимые сочетания заместителей.")
        if biological and settings.language == "en":
            targets = sorted({item["assay"]["target"] for item in biological
                              if item["assay"].get("target")})
            if targets:
                abstract += (" Biological evaluation is described for "
                             + " and ".join(targets) + ".")
        sections.append({"name": "ABSTRACT", "blocks": [
            block("abstract-text", "abstract", [formula_key, *compound_refs,
                                                 *(item["fact_id"] for item in biological)],
                  text=abstract),
        ]})
    payload = {"numbering_order": ("configured_order" if settings.compound_order
                                else "compound_id_ascending"), "numbering_map": numbers,
            **({"document_title": settings.title} if settings.title else {}),
            **({"drafting_references": drafting_references} if drafting_references else {}),
            "sections": sections, "claims": claims, "fact_map": facts,
            "evidence": {key: sources[key] for key in sorted(used_evidence)}, "issues": issues}
    if formula_members:
        from backend.app.patent_formula_set import apply_formula_set
        apply_formula_set(payload, formula_members, settings.language, drawing)
    return payload


def unique_assays(evaluations: list[dict]) -> list[dict]:
    assays = []
    for evaluation in evaluations:
        if evaluation not in assays:
            assays.append(evaluation)
    return assays
