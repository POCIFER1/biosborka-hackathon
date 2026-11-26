from uuid import uuid4

import pytest

from backend.app.match_structures import exact_graph
from backend.app.matching_rules import Code, Entry, RecordRef, match


def entry(*, value="A", namespace="chem", smiles=None, **kwargs):
    return Entry(
        RecordRef(uuid4(), uuid4()),
        code=Code(namespace, value) if value else None,
        graph=exact_graph(smiles=smiles),
        **kwargs,
    )


def decisions(*entries):
    return {item.record: item for item in match(list(entries))}


def test_exact_graph_groups_equivalent_structures():
    first = entry(structure=True, smiles="C(C)O")
    second = entry(structure=True, smiles="OCC", value="B")
    result = decisions(first, second)
    assert result[second.ref].target == result[first.ref].target == first.ref
    assert result[second.ref].relation == "SAME_STRUCTURE"


@pytest.mark.parametrize(("left", "right"), [
    ("C[C@H](O)F", "C[C@@H](O)F"),
    ("C[C@H](O)F", "CC(O)F"),
    ("C[C@H](O)F", "C[C@H](O)F |&1:1|"),
    ("CC(=O)O", "CC(=O)[O-].[Na+]"),
    ("CO", "[13CH3]O"),
    ("CCO", "COC"),
])
def test_same_id_incompatible_graphs_are_not_merged_or_linked(left, right):
    first = entry(structure=True, smiles=left)
    second = entry(structure=True, smiles=right)
    result = entry(role="result_for_compound", smiles=left)
    outcome = decisions(first, second, result)
    assert outcome[first.ref].target != outcome[second.ref].target
    assert outcome[result.ref].status == "CONFLICT"
    assert outcome[result.ref].target is None
    undecorated = entry(role="result_for_compound")
    assert decisions(first, second, undecorated)[undecorated.ref].status == "CONFLICT"
    assert "EXACT_STRUCTURE_MISMATCH" in outcome[result.ref].candidates[1].reasons


def test_scope_reference_and_rejected_candidate():
    first = entry(structure=True, smiles="CC", series="one")
    second = entry(structure=True, smiles="CCC", series="two")
    explicit = entry(role="result_for_compound", series="two")
    no_series = entry(role="result_for_compound")
    other_namespace = entry(role="result_for_compound", namespace="lab")
    graph_only = entry(role="result_for_compound", value=None, smiles="CC")
    result = decisions(first, second, explicit, no_series, other_namespace, graph_only)
    assert result[explicit.ref].target == second.ref
    assert result[explicit.ref].candidates[0].status == "REJECTED"
    assert result[explicit.ref].candidates[0].reasons == ("SERIES_MISMATCH",)
    assert result[no_series.ref].status == "AMBIGUOUS"
    assert result[other_namespace.ref].status == "MISSING"
    assert result[graph_only.ref].status == "AMBIGUOUS"
    assert result[graph_only.ref].target is None
    assert result[graph_only.ref].candidates[0].reasons == ("GRAPH_WITHOUT_REFERENCE",)


def test_alias_links_with_evidence_and_blocks_conflicting_chain():
    a = entry(structure=True, smiles="CC")
    b = entry(structure=True, smiles="CCC", value="B")
    alias = entry(role="alias", value="X", reference=a.code)
    result = entry(role="synthesis", value="X")
    outcome = decisions(a, b, alias, result)
    assert outcome[alias.ref].target == outcome[result.ref].target == a.ref
    assert outcome[result.ref].candidates[0].source.evidence_id == alias.ref.evidence_id
    assert outcome[result.ref].candidates[0].parent_evidence == a.ref

    competitor = entry(role="alias", value="X", reference=b.code)
    transitive = entry(role="alias", value="Y", reference=alias.code)
    outcome = decisions(a, b, alias, competitor, transitive, result)
    assert outcome[alias.ref].status == outcome[competitor.ref].status == "CONFLICT"
    assert outcome[transitive.ref].status == "MISSING"
    assert outcome[result.ref].target is None


def test_results_stay_with_their_explicit_sample_and_batch():
    compound = entry(structure=True, smiles="CC")
    sample = entry(role="sample", value="S", namespace="lab", reference=compound.code, batch="1")
    other = entry(role="sample", value="S", namespace="lab", reference=compound.code, batch="2")
    result = entry(role="result_for_sample", value="S", namespace="lab", batch="2")
    unknown = entry(role="result_for_sample", value="S", namespace="lab")
    wrong = entry(role="result_for_sample", value="S", namespace="lab", batch="3")
    compound_only = entry(role="result_for_compound")
    outcome = decisions(compound, sample, other, result, unknown, wrong, compound_only)
    assert outcome[sample.ref].target == outcome[other.ref].target == compound.ref
    assert outcome[result.ref].target == other.ref
    assert outcome[result.ref].candidates[0].reasons == ("BATCH_MISMATCH",)
    assert outcome[unknown.ref].status == "AMBIGUOUS"
    assert outcome[wrong.ref].status == "MISSING"
    assert outcome[compound_only.ref].target == compound.ref


def test_conflicting_sample_declarations_and_invalid_records_never_confirm():
    a = entry(structure=True, smiles="CC")
    b = entry(structure=True, value="B", smiles="CCC")
    first = entry(role="sample", value="S", reference=a.code)
    second = entry(role="sample", value="S", reference=b.code)
    result = entry(role="result_for_sample", value="S")
    contradictory = entry(role="result_for_sample", value="S", reference=b.code)
    faulty = entry(role="result_for_compound", issues=("FORMULA_CACHE_MISSING",))
    outcome = decisions(a, b, first, second, result, contradictory, faulty)
    assert outcome[first.ref].status == outcome[second.ref].status == "CONFLICT"
    assert outcome[result.ref].target is None
    assert outcome[contradictory.ref].status == "CONFLICT"
    assert outcome[faulty.ref].status == "AMBIGUOUS"


def test_text_candidates_and_unconfigured_rows_are_not_confirmed():
    text_candidate = entry(issues=("TEXT_RELATION_REQUIRES_REVIEW",))
    raw_row = entry()
    a = entry(structure=True, smiles="CC")
    result = decisions(text_candidate, raw_row, a)
    assert result[text_candidate.ref].reasons == ("TEXT_RELATION_REQUIRES_REVIEW",)
    assert result[raw_row.ref].reasons == ("EXPLICIT_ROLE_REQUIRED",)
