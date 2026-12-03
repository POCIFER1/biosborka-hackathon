from io import BytesIO
from types import SimpleNamespace

from docx import Document

from backend.app.material_document import assemble_available, from_sources, render_available
from test_automatic_applications_postgres import structures


def test_source_document_keeps_structures_when_another_file_is_corrupt():
    blobs = {'structures.sdf': structures(), 'broken.docx': b'not a Word document'}
    sources = [SimpleNamespace(id=str(i), version=1, original_name=name, storage_key=name,
        sha256='control', size=len(blob)) for i, (name, blob) in enumerate(blobs.items())]
    storage = SimpleNamespace(read=lambda key, *args: blobs[key])
    payload = from_sources(sources, storage)
    assert len(payload['claims']) == 2
    assert any(issue['code'] == 'SOURCE_PARSE_REVIEW_REQUIRED' for issue in payload['issues'])
    document = Document(BytesIO(assemble_available(payload)))
    assert len(document.inline_shapes) == 2


def test_unverified_translation_is_a_task_and_cannot_replace_scientific_numbers():
    class BadTranslation:
        version = 'control-translator'

        def extract(self, **kwargs):
            return '{"english":"Material 99 mg"}'

    payload = {'document_title': 'Patent application draft', 'claims': [], 'fact_map': {}, 'issues': [],
        'sections': [{'name': 'EXAMPLES', 'blocks': [{'kind': 'prose', 'id': 'source',
            'text': 'Материал 10 mg', 'fact_ids': []}]}]}
    result = render_available(payload, BadTranslation())
    assert payload['sections'][0]['blocks'][0]['text'] == 'Материал 10 mg'
    assert any(issue['code'] == 'SOURCE_TRANSLATION_REQUIRED' for issue in result['issues'])
    document = Document(BytesIO(assemble_available(result)))
    assert not any('99 mg' in p.text or 'Материал' in p.text for p in document.paragraphs)


def test_progress_contains_later_claims_and_full_source_coverage():
    snapshots = []
    payload = {'document_title': 'Patent application draft', 'claims': [], 'fact_map': {}, 'issues': [],
        'sections': [{'name': 'EXAMPLES', 'blocks': [{'kind': 'source_disclosure', 'id': 'methods',
            'caption': 'Experimental procedures', 'source_name': 'Source 1', 'fact_ids': [],
            'items': [{'kind': 'text', 'text': f'Method {n}: material {n} mg.', 'locator': {'paragraph': n}}
                      for n in range(1, 13)]}]},
            {'name': 'CLAIMS', 'blocks': [{'kind': 'prose', 'id': 'claim', 'fact_ids': [], 'text': 'A compound of Formula (I).'}]}]}
    result = render_available(payload, on_progress=snapshots.append)
    assert len(snapshots) == 2
    assert snapshots[0]['coverage_report']['included_passages'] == 5
    assert any(item.get('text') == 'A compound of Formula (I).' for item in snapshots[0]['english_content'])
    assert result['coverage_report']['remaining_passages'] == 0
    assert result['coverage_report']['source_passages'] == 12


def test_source_result_cells_remain_a_native_table_with_complete_coverage():
    values = [['Compound', 'IC50, nM'], ['1', '9.5']]
    payload = {'document_title': 'Patent application draft', 'claims': [], 'fact_map': {}, 'issues': [],
        'sections': [{'name': 'EXAMPLES', 'blocks': [{'kind': 'source_disclosure', 'id': 'results',
            'caption': 'Experimental results', 'source_name': 'Source 1', 'fact_ids': [],
            'items': [{'kind': 'text', 'text': value, 'locator': {'table': 1, 'row': row, 'column': column}}
                for row, cells in enumerate(values, 1) for column, value in enumerate(cells, 1)]}]}]}
    result = render_available(payload)
    document = Document(BytesIO(assemble_available(result)))
    assert len(document.tables) == 1
    assert [[cell.text for cell in row.cells] for row in document.tables[0].rows] == values
    assert not any(paragraph.text == '9.5' for paragraph in document.paragraphs)
    assert result['coverage_report']['source_passages'] == result['coverage_report']['included_passages'] == 4
    assert len(payload['sections'][0]['blocks'][0]['items']) == 4
