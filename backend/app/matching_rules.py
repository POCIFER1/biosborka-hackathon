from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import Literal
from uuid import UUID


Role = Literal["alias", "sample", "result_for_sample", "result_for_compound", "synthesis"]
Relation = Literal[
    "SAME_STRUCTURE", "ALIAS_OF", "SAMPLE_OF", "RESULT_FOR_SAMPLE",
    "RESULT_FOR_COMPOUND", "SYNTHESIS_OF",
]
Status = Literal["CONFIRMED_ALGORITHMIC", "AMBIGUOUS", "CONFLICT", "MISSING", "REJECTED"]
RELATIONS: dict[Role, Relation] = {
    "alias": "ALIAS_OF",
    "sample": "SAMPLE_OF",
    "result_for_sample": "RESULT_FOR_SAMPLE",
    "result_for_compound": "RESULT_FOR_COMPOUND",
    "synthesis": "SYNTHESIS_OF",
}


@dataclass(frozen=True)
class Code:
    namespace: str
    value: str


@dataclass(frozen=True)
class RecordRef:
    id: UUID
    evidence_id: UUID


@dataclass(frozen=True)
class Entry:
    ref: RecordRef
    code: Code | None = None
    reference: Code | None = None
    role: Role | None = None
    structure: bool = False
    graph: str | None = None
    series: str | None = None
    batch: str | None = None
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class Binding:
    source: Entry
    target: Entry | None
    graph: str | None
    compound: Entry | None = None


@dataclass(frozen=True)
class Candidate:
    source: RecordRef
    target: RecordRef | None
    status: Status
    reasons: tuple[str, ...]
    parent_evidence: RecordRef | None = None


@dataclass(frozen=True)
class Decision:
    record: RecordRef
    relation: Relation | None
    status: Status
    reasons: tuple[str, ...]
    candidates: tuple[Candidate, ...] = ()
    target: RecordRef | None = None
    graph: str | None = None


def resolve(
    entry: Entry,
    relation: Relation,
    code: Code | None,
    index: dict[Code, list[Binding]],
    expected_compound: RecordRef | None = None,
) -> tuple[Decision, Binding | None]:
    candidates = []
    viable: dict[RecordRef, Binding] = {}
    usable = []
    conflicts = False
    incomplete = False
    for binding in index.get(code, ()) if code else ():
        source = binding.source
        reasons = []
        if entry.series and source.series and entry.series != source.series:
            reasons.append("SERIES_MISMATCH")
        if relation == "RESULT_FOR_SAMPLE" and entry.batch and source.batch:
            if entry.batch != source.batch:
                reasons.append("BATCH_MISMATCH")
        if reasons:
            status = "REJECTED"
        elif expected_compound and binding.compound and expected_compound != binding.compound.ref:
            reasons.append("COMPOUND_REFERENCE_MISMATCH")
            status = "CONFLICT"
            conflicts = True
        elif entry.graph and binding.graph and entry.graph != binding.graph:
            reasons.append("EXACT_STRUCTURE_MISMATCH")
            status = "CONFLICT"
            conflicts = True
        elif (
            binding.target is None
            or (entry.series and not source.series)
            or (relation == "RESULT_FOR_SAMPLE" and entry.batch != source.batch)
        ):
            reasons.append("UNRESOLVED_SCOPE_OR_REGISTRY_ENTRY")
            status = "AMBIGUOUS"
            incomplete = True
        else:
            status = "AMBIGUOUS"
            reasons.append("EXACT_NAMESPACED_REFERENCE")
            viable[binding.target.ref] = binding
            usable.append(binding)
        candidates.append(Candidate(
            source.ref, binding.target.ref if binding.target else None, status, tuple(reasons),
            binding.compound.ref if binding.compound else None,
        ))
    selected = None
    if conflicts:
        status, reasons = "CONFLICT", ("CONTRADICTORY_REFERENCE",)
    elif relation != "RESULT_FOR_SAMPLE" and overlapping_targets(usable):
        status, reasons = "CONFLICT", ("CODE_POINTS_TO_DIFFERENT_STRUCTURES",)
        candidates = [
            replace(item, status=status, reasons=reasons)
            if item.reasons == ("EXACT_NAMESPACED_REFERENCE",) else item
            for item in candidates
        ]
    elif entry.issues:
        status, reasons = "AMBIGUOUS", entry.issues
    elif incomplete or len(viable) > 1:
        status, reasons = "AMBIGUOUS", ("REFERENCE_NOT_UNIQUE_OR_SCOPE_INCOMPLETE",)
    elif viable:
        selected = next(iter(viable.values()))
        status, reasons = "CONFIRMED_ALGORITHMIC", ("UNIQUE_EXPLICIT_REFERENCE",)
    else:
        status, reasons = "MISSING", (("NO_ELIGIBLE_REFERENCE" if code else "MISSING_SCOPED_ID"),)
    target = selected.target.ref if selected and selected.target else None
    if target:
        candidates = [
            Candidate(item.source, item.target, status, item.reasons, item.parent_evidence)
            if item.target == target and item.reasons == ("EXACT_NAMESPACED_REFERENCE",) else item
            for item in candidates
        ]
    return Decision(entry.ref, relation, status, reasons, tuple(candidates), target), selected


def compatible_scope(left: str | None, right: str | None) -> bool:
    return left is None or right is None or left == right


def overlapping_targets(bindings: list[Binding]) -> bool:
    by_series: dict[str | None, RecordRef] = {}
    targets: set[RecordRef] = set()
    for binding in bindings:
        if binding.target is None:
            continue
        series, target = binding.source.series, binding.target.ref
        if by_series.get(series, target) != target or by_series.get(None, target) != target:
            return True
        targets.add(target)
        if series is None and len(targets) > 1:
            return True
        by_series[series] = target
    return False


def invalidate(decision: Decision, reason: str, extra: list[Candidate]) -> Decision:
    candidates = tuple(
        replace(item, status="AMBIGUOUS") if item.status == "CONFIRMED_ALGORITHMIC" else item
        for item in decision.candidates
    )
    return replace(decision, status="CONFLICT", reasons=(reason,),
                   candidates=(*candidates, *extra), target=None)


def match(entries: list[Entry]) -> Iterator[Decision]:
    primary: dict[Code, list[Binding]] = defaultdict(list)
    compounds: dict[str, Entry] = {}
    for entry in entries:
        if not entry.structure:
            continue
        anchor = compounds.setdefault(entry.graph, entry) if entry.graph else None
        if entry.code:
            primary[entry.code].append(Binding(entry, anchor, entry.graph))
        yield Decision(
            entry.ref, "SAME_STRUCTURE",
            "CONFIRMED_ALGORITHMIC" if anchor else "MISSING",
            ("EXACT_GRAPH" if anchor else "INVALID_STRUCTURE",),
            target=anchor.ref if anchor else None, graph=entry.graph,
        )

    aliases: dict[Code, list[Binding]] = defaultdict(list)
    pending_aliases = []
    for entry in entries:
        if entry.role == "alias":
            decision, selected = resolve(entry, "ALIAS_OF", entry.reference, primary)
            if not entry.code:
                decision = Decision(entry.ref, "ALIAS_OF", "MISSING", ("MISSING_ALIAS_ID",),
                                    decision.candidates)
            else:
                aliases[entry.code].append(Binding(
                    entry, selected.target if selected else None, selected.graph if selected else None,
                    selected.source if selected else None,
                ))
            pending_aliases.append((entry, decision))

    blocked_aliases = set()
    for entry, decision in pending_aliases:
        if decision.target and entry.code:
            competitors = [
                Candidate(item.source.ref, item.target.ref if item.target else None,
                          "CONFLICT", ("ALIAS_CODE_COLLISION",), item.compound.ref if item.compound
                          else None)
                for item in [*primary.get(entry.code, ()), *aliases[entry.code]]
                if item.source.ref != entry.ref
                and compatible_scope(entry.series, item.source.series)
                and (item.target is None or item.target.ref != decision.target)
            ]
            if competitors:
                blocked_aliases.add(entry.ref)
                decision = invalidate(decision, "ALIAS_CODE_COLLISION", competitors)
        yield decision

    # Keep conflicting alias assertions visible to lookups. They cannot create alias chains.
    compound_codes = {
        code: [*primary.get(code, ()), *(
            Binding(item.source, None, item.graph, item.compound)
            if item.source.ref in blocked_aliases else item for item in aliases.get(code, ())
        )]
        for code in primary.keys() | aliases.keys()
    }
    samples: dict[Code, list[Binding]] = defaultdict(list)
    pending_samples = []
    for entry in entries:
        if entry.role != "sample":
            continue
        decision, selected = resolve(entry, "SAMPLE_OF", entry.reference, compound_codes)
        if not entry.code:
            decision = Decision(entry.ref, "SAMPLE_OF", "MISSING", ("MISSING_SAMPLE_ID",),
                                decision.candidates)
        else:
            samples[entry.code].append(Binding(
                entry, entry if selected else None, selected.graph if selected else None,
                selected.target if selected else None,
            ))
        pending_samples.append((entry, decision))

    for entry, decision in pending_samples:
        competitors = [
            Candidate(item.source.ref, item.target.ref if item.target else None,
                      "CONFLICT", ("SAMPLE_CODE_COLLISION",), item.compound.ref if item.compound
                      else None)
            for item in samples.get(entry.code, ())
            if item.source.ref != entry.ref
            and compatible_scope(entry.series, item.source.series)
            and compatible_scope(entry.batch, item.source.batch)
            and item.compound and item.compound.ref != decision.target
        ]
        if decision.target and competitors:
            decision = invalidate(decision, "SAMPLE_CODE_COLLISION", competitors)
            samples[entry.code] = [
                Binding(item.source, None, item.graph, item.compound)
                if item.source.ref == entry.ref else item for item in samples[entry.code]
            ]
        yield decision

    for entry in entries:
        if entry.role in ("result_for_sample", "result_for_compound", "synthesis"):
            index = samples if entry.role == "result_for_sample" else compound_codes
            expected = None
            if entry.role == "result_for_sample" and entry.reference:
                parent, _ = resolve(entry, "RESULT_FOR_COMPOUND", entry.reference, compound_codes)
                expected = parent.target
                if expected is None:
                    yield Decision(entry.ref, "RESULT_FOR_SAMPLE", parent.status,
                                   ("UNRESOLVED_COMPOUND_REFERENCE",), parent.candidates)
                    continue
            decision, _ = resolve(entry, RELATIONS[entry.role], entry.code, index, expected)
            if (entry.role != "result_for_sample" and decision.status == "MISSING"
                    and entry.graph in compounds):
                anchor = compounds[entry.graph]
                candidate = Candidate(anchor.ref, anchor.ref, "AMBIGUOUS", ("GRAPH_WITHOUT_REFERENCE",))
                decision = replace(decision, status="AMBIGUOUS", reasons=candidate.reasons,
                                   candidates=(*decision.candidates, candidate))
            yield decision
        elif entry.role is None and not entry.structure:
            yield Decision(entry.ref, None, "AMBIGUOUS", entry.issues or ("EXPLICIT_ROLE_REQUIRED",))
