"""Conservative, finite observed subfamilies for specialist review."""
from collections import defaultdict

from rdkit import Chem

from backend.app.intake import digest
from backend.app.markush_hierarchy import compare_formulas
from backend.app.markush_types import MarkushModel


def observed_subfamilies(model: MarkushModel):
    groups = defaultdict(list)
    for assignment in model.observed_combinations:
        profile = []
        for site, fragment in sorted(assignment.items()):
            molecule = Chem.MolFromSmiles(fragment, sanitize=False)
            if molecule is None:
                return []
            molecule.UpdatePropertyCache(strict=False)
            Chem.GetSymmSSSR(molecule)
            heteroatoms = tuple(sorted(atom.GetAtomicNum() for atom in molecule.GetAtoms()
                                      if atom.GetAtomicNum() not in {0, 1, 6}))
            rings = tuple(sorted(len(ring) for ring in molecule.GetRingInfo().AtomRings()))
            profile.append((site, heteroatoms, rings))
        groups[tuple(profile)].append(assignment)
    candidates = []
    for profile, assignments in sorted(groups.items()):
        if not 2 <= len(assignments) < len(model.observed_combinations):
            continue
        raw = model.model_dump(mode="json", exclude_none=True)
        raw.update(level="A", observed_combinations=assignments,
                   group_definitions={site: sorted({item[site] for item in assignments})
                                      for site in model.group_definitions})
        # Typed two-port domains are revalidated rather than copied after narrowing.
        if raw.get("group_kinds"):
            raw["group_kinds"] = {key: kind for key, kind in raw["group_kinds"].items()
                                  if len(raw["group_definitions"][key]) > 1}
            if not raw["group_kinds"]:
                continue
        child = MarkushModel.model_validate(raw)
        proof = compare_formulas(child, model)
        if proof["relation"] != "SUBSET":
            continue
        candidates.append({"id": digest(child.model_dump(mode="json")),
                           "model": child, "profile": profile, "relation": proof,
                           "status": "PROPOSED_OBSERVED_ONLY", "new_structures": 0})
    return candidates
