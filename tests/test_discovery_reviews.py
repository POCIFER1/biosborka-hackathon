from io import BytesIO, StringIO

from docx import Document
import pytest
from rdkit import Chem

from backend.app.domain import Problem
from backend.app.discovery_review_types import DiscoveryReviewInput
from backend.app.parsing import parse_original
from backend.app.parsing_types import FileSettings
from backend.app.source_discovery import infer_plan
from test_source_discovery import structures, results_document


def ambiguous_sources():
    stream = StringIO()
    writer = Chem.SDWriter(stream)
    for number, molecule in enumerate(Chem.ForwardSDMolSupplier(BytesIO(structures())), 1):
        molecule.SetProp("ID", f"ALT-{number}")
        writer.write(molecule)
    writer.flush()
    return [("graphs.sdf", stream.getvalue().encode()), ("results.docx", results_document())]


def question(plan, code):
    return next(row for row in plan["issues"] if row["code"] == code)


def select(plan, code, option_id, **kwargs):
    q = question(plan, code)
    return {q["id"]: {"question_id": q["id"], "option_id": option_id, **kwargs}}


def unit_sources():
    doc = Document(BytesIO(results_document(unknown_unit=True)))
    doc.add_paragraph("Results in this table are expressed in nM.")
    stream = BytesIO()
    doc.save(stream)
    return [("graphs.sdf", structures()), ("results.docx", stream.getvalue())]


def sample_sources(suffix="csv"):
    rows = [["Compound", "Sample", "Batch", "IC50 (nM)"],
            ["LAB-1", "sample-7", "batch-A", "12"], ["LAB-2", "sample-7", "batch-B", "24"]]
    if suffix == "csv":
        blob = "\n".join(",".join(row) for row in rows).encode()
    else:
        doc = Document()
        table = doc.add_table(rows=len(rows), cols=4)
        for output, source in zip(table.rows, rows):
            for cell, value in zip(output.cells, source):
                cell.text = value
        stream = BytesIO()
        doc.save(stream)
        blob = stream.getvalue()
    return [("graphs.sdf", structures()), ("samples." + suffix, blob)]


def test_choices_bind_to_source_hash_and_preserve_prior_plan():
    sources = ambiguous_sources()
    before = infer_plan(sources)
    answers = select(before, "AMBIGUOUS_STRUCTURE_ID_PROPERTIES", "property:Compound_ID")
    after = infer_plan(sources, answers=answers)
    assert before["status"] == "NEEDS_REVIEW" and after["status"] == "READY_FOR_EXTRACTION"
    assert after["parsing"]["files"]["graphs.sdf"]["sdf_id_property"] == "Compound_ID"
    assert any(item.get("answer") == next(iter(answers.values())) for item in after["evidence"])
    assert question(before, "AMBIGUOUS_STRUCTURE_ID_PROPERTIES")["excerpt"]
    changed = [(name, blob.replace(b"ALT-2", b"ALT-X")) for name, blob in sources]
    new_plan = infer_plan(changed, answers=answers)
    assert new_plan["status"] == "NEEDS_REVIEW"
    assert question(new_plan, "AMBIGUOUS_STRUCTURE_ID_PROPERTIES")["id"] not in answers


def test_unit_answer_requires_exact_source_citation():
    sources = unit_sources()
    plan = infer_plan(sources)
    answers = select(plan, "MEASUREMENT_UNIT_UNRESOLVED", "nM")
    with pytest.raises(Problem, match="source passage"):
        infer_plan(sources, answers=answers)
    context = next(c for c in plan["review_contexts"] if "expressed in nM" in c["excerpt"])
    next(iter(answers.values()))["citation"] = {"context_id": context["id"], "quote": context["excerpt"]}
    after = infer_plan(sources, answers=answers)
    assert after["status"] == "READY_FOR_EXTRACTION"
    assert after["parsing"]["files"]["results.docx"]["document_result_tables"][0]["unit"] == "nM"
    next(iter(answers.values()))["citation"]["quote"] = "Invented confirmation nM"
    with pytest.raises(Problem, match="pinned source"):
        infer_plan(sources, answers=answers)


def test_free_configuration_and_fake_order_confirmation_are_rejected():
    plan = infer_plan([("graphs.sdf", structures(properties=False))])
    with pytest.raises(Problem):
        infer_plan([("graphs.sdf", structures(properties=False))], answers=select(
            plan, "STRUCTURE_IDENTIFIERS_UNRESOLVED", "confirm_sequence"))
    with pytest.raises(ValueError):
        DiscoveryReviewInput.model_validate({"expected_version": 0, "reviewer_id": "expert",
            "rationale": "reason", "answers": [{"question_id": "q", "option_id": "x"}],
            "parsing": {"defaults": {}}})


@pytest.mark.parametrize("suffix", ["csv", "docx"])
def test_sample_scope_choice_preserves_compound_sample_and_batch(suffix):
    sources = sample_sources(suffix)
    before = infer_plan(sources)
    after = infer_plan(sources, answers=select(before, "SAMPLE_SPECIFICITY_REQUIRES_REVIEW", "samples"))
    assert after["status"] == "READY_FOR_EXTRACTION", after["issues"]
    name, blob = sources[1]
    records = list(parse_original(blob, name, FileSettings.model_validate(after["parsing"]["files"][name])))
    samples = [row for row in records if row.kind == "sample"]
    results = [row for row in records if row.kind == "table_row"]
    assert len(samples) == len(results) == 2
    assert [row.normalized["fields"]["compound_id"] for row in samples] == ["LAB-1", "LAB-2"]
    assert [row.normalized["fields"]["batch"] for row in results] == ["batch-A", "batch-B"]
    assert all(row.normalized["identifier"]["value"] == "sample-7" for row in samples)


def test_unknown_alias_is_deferred_without_becoming_confirmed():
    sources = [("graphs.sdf", structures()), ("results.csv", b"Compound,IC50 (nM)\nOTHER,3\n")]
    before = infer_plan(sources)
    after = infer_plan(sources, answers=select(before, "RESULT_IDENTIFIERS_UNRESOLVED", "match_review"))
    assert after["status"] == "READY_FOR_EXTRACTION"
    assert question(after, "RESULT_IDENTIFIERS_UNRESOLVED")["status"] == "DEFERRED_TO_MATCH_REVIEW"
    row, = parse_original(sources[1][1], sources[1][0],
                          FileSettings.model_validate(after["parsing"]["files"]["results.csv"]))
    assert row.normalized["identifier"]["value"] == "OTHER"


def test_spreadsheet_sample_metadata_preserves_displayed_leading_zeroes():
    from openpyxl import Workbook
    book = Workbook()
    sheet = book.active
    sheet.append(["Compound", "Sample", "Batch", "IC50 (nM)"])
    sheet.append([1, "sample-1", 7, 12])
    sheet["A2"].number_format = "000"
    sheet["C2"].number_format = "0000"
    stream = BytesIO()
    book.save(stream)
    sources = [("graphs.sdf", structures().replace(b"LAB-1", b"001").replace(b"LAB-2", b"002")),
               ("samples.xlsx", stream.getvalue())]
    before = infer_plan(sources)
    after = infer_plan(sources, answers=select(before, "SAMPLE_SPECIFICITY_REQUIRES_REVIEW", "samples"))
    assert after["status"] == "READY_FOR_EXTRACTION", after["issues"]
    config = FileSettings.model_validate(after["parsing"]["files"]["samples.xlsx"])
    sample, result = parse_original(stream.getvalue(), "samples.xlsx", config)
    assert sample.normalized["fields"]["compound_id"] == "001"
    assert result.normalized["fields"]["batch"] == "0007"
    assert result.raw["cells"][0]["value"] == 1
