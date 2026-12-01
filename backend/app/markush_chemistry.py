from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import islice, product
from math import prod

from rdkit import Chem, rdBase

from backend.app.markush_types import Assignment, AttachmentSite, CoverageDecision, MarkushModel
from backend.app.match_structures import exact_graph
from backend.app.variable_scaffold import with_atom_states

BONDS = {"SINGLE", "DOUBLE", "TRIPLE"}
MAPPING_LIMIT = 256
CORE_ATOM = "_markushCoreAtom"
ATTACHMENT = "_markushAttachment"


def molecule(smiles: str, *, split: bool = False):
    params = Chem.SmilesParserParams()
    params.removeHs = False
    params.parseName = False
    params.sanitize = not split
    with rdBase.BlockLogs():
        mol = Chem.MolFromSmiles(smiles, params)
    if (mol is None or not mol.GetNumAtoms() or len(Chem.GetMolFrags(mol)) != 1
            or mol.GetStereoGroups() or any(
                str(bond.GetBondType()) not in BONDS | {"AROMATIC"} for bond in mol.GetBonds()
            )):
        return None
    return mol


def attachments(mol, *, split: bool = False) -> dict[str, AttachmentSite] | None:
    sites = {}
    for atom in mol.GetAtoms():
        label = atom.GetAtomMapNum()
        if atom.GetAtomicNum() != 0:
            if label:
                return None
            continue
        if (not 0 < label < 10**9 or atom.GetDegree() != 1
                or atom.GetIsotope() or atom.GetFormalCharge()
                or atom.GetNeighbors()[0].GetAtomicNum() == 0):
            return None
        bond = str(atom.GetBonds()[0].GetBondType())
        if (bond not in BONDS and not (split and bond == "AROMATIC")) or f"R{label}" in sites:
            return None
        sites[f"R{label}"] = AttachmentSite(
            core_atom_index=atom.GetNeighbors()[0].GetIdx(), dummy_atom_index=atom.GetIdx(),
            bond=bond,
        )
    return sites


def canonical_fragment(smiles: str, label: str, site: AttachmentSite) -> str | None:
    return canonical_group(smiles, {label: site})


def canonical_group(smiles: str, expected: dict[str, AttachmentSite], *, split: bool = False):
    mol = molecule(smiles, split=split)
    sites = attachments(mol, split=split) if mol is not None else None
    if (not sites or sites.keys() != expected.keys()
            or any(sites[label].bond != site.bond for label, site in expected.items())):
        return None
    return Chem.MolToSmiles(mol, isomericSmiles=True, allBondsExplicit=split)


def assignment_key(groups: Assignment) -> tuple[tuple[str, str], ...]:
    return tuple(sorted(groups.items()))


def allowed(groups: Assignment, model: MarkushModel) -> bool:
    return (
        groups.keys() == model.group_definitions.keys()
        and all(fragment in model.group_definitions[label] for label, fragment in groups.items())
        and not any(rule.groups.items() <= groups.items() for rule in model.exclusions)
    )


def stereo_counts(mol) -> tuple[int, int]:
    return (
        sum(atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED for atom in mol.GetAtoms()),
        sum(bond.GetStereo() not in {Chem.BondStereo.STEREONONE, Chem.BondStereo.STEREOANY}
            for bond in mol.GetBonds()),
    )


class Assembler:
    def __init__(self, core, smarts: str, group_ports: dict[str, list[str]] | None = None,
                 atom_positions: dict[str, int] | None = None):
        self.core = core
        self.atom_positions = atom_positions or {}
        self.split = group_ports is not None
        self.core_sites = attachments(core, split=self.split) or {}
        self.group_ports = (group_ports if group_ports is not None
                            else {label: [label] for label in self.core_sites})
        with rdBase.BlockLogs():
            self.query = Chem.MolFromSmarts(smarts)
        self.query_labels = [
            (atom.GetIdx(), atom.GetAtomMapNum()) for atom in self.query.GetAtoms()
            if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum()
        ] if self.query is not None else []

    def assemble(self, groups: Assignment) -> tuple[str | None, str | None]:
        if groups.keys() != self.group_ports.keys() | self.atom_positions.keys():
            return None, "INVALID_ASSEMBLY"
        pieces = with_atom_states(self.core, {
            index: groups[label] for label, index in self.atom_positions.items()
        }, split=self.split)
        if pieces is None:
            return None, "INVALID_ATOM_COMBINATION"
        for atom in pieces.GetAtoms():
            if atom.GetAtomicNum():
                atom.SetBoolProp(CORE_ATOM, True)
        for label, smiles in groups.items():
            if label in self.atom_positions:
                continue
            fragment = molecule(smiles, split=self.split)
            sites = attachments(fragment, split=self.split) if fragment is not None else None
            if (not sites or sites.keys() != set(self.group_ports[label])
                    or any(site.bond != self.core_sites[port].bond for port, site in sites.items())):
                return None, "INVALID_ASSEMBLY"
            anchor_labels = defaultdict(list)
            for port, site in sites.items():
                anchor_labels[site.core_atom_index].append(port[1:])
            for atom_index, labels in anchor_labels.items():
                fragment.GetAtomWithIdx(atom_index).SetProp(ATTACHMENT, ",".join(labels))
            pieces = Chem.CombineMols(pieces, fragment)

        try:
            with rdBase.BlockLogs():
                expected_stereo = stereo_counts(pieces)
                mol = Chem.molzip(pieces)
                Chem.SanitizeMol(mol)
                Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
                if (len(Chem.GetMolFrags(mol)) != 1 or stereo_counts(mol) != expected_stereo
                        or any(atom.GetAtomicNum() == 0 for atom in mol.GetAtoms())):
                    return None, "INVALID_ASSEMBLY"
                issue = self.check_core(mol)
                if issue:
                    return None, issue
                mol = Chem.RemoveHs(mol)
                graph = exact_graph(smiles=Chem.MolToCXSmiles(mol))
                unspecified = any(info.specified != Chem.StereoSpecified.Specified
                                  for info in Chem.FindPotentialStereo(mol))
            if graph is not None:
                return graph, "UNASSIGNED_STEREO" if unspecified else None
        except (ValueError, RuntimeError):
            pass
        return None, "INVALID_ASSEMBLY"

    def check_core(self, mol) -> str | None:
        if self.query is None:
            return "INVALID_CORE"
        labelled = {index for index, _ in self.query_labels}
        mol = Chem.AddHs(mol)
        fixed = {atom.GetIdx() for atom in mol.GetAtoms() if atom.HasProp(CORE_ATOM)}
        attached = {
            int(label): atom.GetIdx()
            for atom in mol.GetAtoms() if atom.HasProp(ATTACHMENT)
            for label in atom.GetProp(ATTACHMENT).split(",")
        }
        matches = mol.GetSubstructMatches(
            self.query, uniquify=False, useChirality=True, maxMatches=MAPPING_LIMIT,
        )
        for match in matches:
            if ({index for i, index in enumerate(match) if i not in labelled} == fixed
                    and all(match[i] == attached.get(label) for i, label in self.query_labels)):
                return None
        return "CORE_MAPPING_LIMIT" if len(matches) == MAPPING_LIMIT else "CORE_QUERY_MISMATCH"


def model_core(model):
    if model.atom_positions:
        try:
            mol = Chem.MolFromMolBlock(model.core_mol_block, removeHs=False,
                                      sanitize=model.group_ports is None)
            if mol is None or any(index >= mol.GetNumAtoms()
                                  for index in model.atom_positions.values()):
                return None
            if model.group_ports is not None:
                mol.UpdatePropertyCache(strict=False)
                Chem.GetSymmSSSR(mol)
            from backend.app.variable_scaffold import atom_state
            if any(atom_state(mol.GetAtomWithIdx(index)) != "aromatic_CH"
                   for index in model.atom_positions.values()):
                return None
            if Chem.MolToSmiles(mol, allBondsExplicit=model.group_ports is not None) \
                    != model.mapped_core_smiles:
                return None
            return mol
        except (ValueError, RuntimeError):
            return None
    return molecule(model.mapped_core_smiles, split=model.group_ports is not None)


@dataclass
class EvaluatedScope:
    upper_bound: int
    scanned: int = 0
    graphs: dict[str, list[Assignment]] = field(default_factory=lambda: defaultdict(list))
    rejected: dict[str, int] = field(default_factory=lambda: defaultdict(int))

    @property
    def complete(self) -> bool:
        return self.scanned == self.upper_bound and "CORE_MAPPING_LIMIT" not in self.rejected

    def match(self, graph: str | None) -> CoverageDecision:
        combinations = self.graphs.get(graph, []) if graph else []
        if combinations:
            return CoverageDecision("MATCH", combinations)
        return CoverageDecision("NO_MATCH" if graph and self.complete else "UNKNOWN", [])

    def summary(self) -> dict:
        return {
            "combination_upper_bound": str(self.upper_bound),
            "combinations_scanned": self.scanned,
            "verified_distinct_structures": len(self.graphs),
            "exact_distinct_structures": len(self.graphs) if self.complete else None,
            "rejected_combinations": dict(self.rejected),
        }


def evaluate_scope(
    model: MarkushModel, assembler: Assembler, observed: dict[str, list[Assignment]],
    limit: int, checkpoint: Callable[[], None],
) -> EvaluatedScope:
    slots = list(model.group_definitions)
    if model.level == "A":
        scope = EvaluatedScope(len(model.observed_combinations))
        candidates = iter(model.observed_combinations)
    else:
        definitions = list(model.group_definitions.values())
        scope = EvaluatedScope(prod(map(len, definitions)))
        candidates = (
            dict(zip(slots, values, strict=True)) for values in islice(product(*definitions), limit)
        )

    known = {}
    for graph, assignments in observed.items():
        for groups in assignments:
            if allowed(groups, model):
                known[assignment_key(groups)] = graph
                scope.graphs[graph].append(groups)

    for groups in candidates:
        checkpoint()
        scope.scanned += 1
        if not allowed(groups, model):
            scope.rejected["COMBINATION_EXCLUDED"] += 1
        elif assignment_key(groups) not in known:
            graph, issue = assembler.assemble(groups)
            if graph is not None and (issue is None or graph in observed):
                scope.graphs[graph].append(groups)
            else:
                scope.rejected[issue] += 1
    return scope
