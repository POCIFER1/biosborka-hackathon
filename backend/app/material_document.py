"""Best available review document assembled with the existing parsers and renderer."""
from base64 import b64decode
from copy import deepcopy
from collections import Counter
from hashlib import sha256
from io import BytesIO
from itertools import groupby
from pathlib import PurePosixPath
import re

from docx import Document

from backend.app.domain import Problem
from backend.app.patent_english import CYRILLIC, translate_text


def source_tables(items):
    """Present contiguous source cells as a native table, retaining raw locators."""
    from backend.app.patent_docx import Text, Grid
    def key(item):
        location = (item.source or {}).get('source_locator', {}) if isinstance(item, Text) else {}
        if all(name in location for name in ('table', 'row', 'column')):
            return item.source['block_id'], location['table']
        return None
    counts = Counter(key(item) for item in items)
    result, sources = [], {}
    for identity, group in groupby(items, key):
        group = list(group)
        coordinates = [(item.source['source_locator']['row'], item.source['source_locator']['column'])
                       for item in group] if identity is not None else []
        if identity is None or len(group) != counts[identity] or len(set(coordinates)) != len(group):
            result.extend(group)
            continue
        rows = [[''] * max(column for _, column in coordinates) for _ in range(max(row for row, _ in coordinates))]
        for item, (row, column) in zip(group, coordinates, strict=True):
            rows[row - 1][column - 1] = item.value
        table = Grid(rows)
        result.append(table)
        sources[id(table)] = group
    return result, sources


def render_available(payload, llm=None, checkpoint=lambda: None, *, artifact_store=None, on_progress=None, on_status=None):
    """Translation failures become tasks, never invented scientific translations."""
    result = deepcopy(payload)
    translations, cache = {}, {}
    # Keep machine locators in the evidence map, outside the scientific prose.
    for section in result['sections']:
        for block in section['blocks']:
            if block['kind'] == 'activity_table':
                for row in block['rows']:
                    row['assay'] = {key: value for key, value in row['assay'].items()
                        if not (key in {'assay_id', 'protocol_ref'} and
                                re.match(r'^[0-9a-f]{12,}:', str(value)))
                        and not (key == 'conditions' and str(value).startswith('DOCX paragraphs '))}

    def artifact(key, context, generate):
        if key not in cache:
            cache[key] = artifact_store(key, context, generate) if artifact_store else generate()
        return cache[key]

    def transform(text):
        if not CYRILLIC.search(text):
            return text
        key = sha256(text.encode()).hexdigest()
        if key in translations:
            return translations[key]['english']
        checkpoint()
        try:
            value = translate_text(text, llm, artifact, checkpoint)
        except (Problem, ValueError, OSError):
            value = ''
            result['issues'].append({'code': 'SOURCE_TRANSLATION_REQUIRED', 'source_text_hash': key,
                                     'remediation': 'Translate and verify the preserved original passage.'})
        translations[key] = {'source': text, 'english': value}
        return value

    # Track progress privately; publish only the final assembled document.
    from backend.app.patent_docx import Text, Grid, document_content
    from base64 import b64encode
    source_texts = [item['text'] for section in result['sections'] for block in section['blocks']
                    if block['kind'] == 'source_disclosure' for item in block['items'] if item['kind'] == 'text']
    source_block_ids = {block['id'] for section in result['sections'] for block in section['blocks'] if block['kind'] == 'source_disclosure'}
    items, table_sources = source_tables(list(document_content(result, 'en')))
    image_checks = {}
    def encode(item, text_transform):
        if isinstance(item, Text):
            return {'kind': 'text', 'text': text_transform(item.value), 'style': item.style,
                **({'block_id': item.source['block_id']} if item.source and 'block_id' in item.source else {})}
        if isinstance(item, Grid):
            return {'kind': 'table', 'rows': [[text_transform(cell) for cell in row] for row in item.rows]}
        from docx.image.image import Image
        from docx.image.exceptions import InvalidImageStreamError, UnexpectedEndOfFileError, UnrecognizedImageError
        image_key = sha256(item.png).hexdigest()
        if image_key not in image_checks:
            try:
                Image.from_blob(item.png)
                image_checks[image_key] = True
            except (ValueError, InvalidImageStreamError, UnexpectedEndOfFileError, UnrecognizedImageError):
                image_checks[image_key] = False
                result['issues'].append({'code': 'SOURCE_FIGURE_REVIEW_REQUIRED', 'image_hash': image_key})
        if not image_checks[image_key]:
            return {'kind': 'text', 'text': 'A source figure requires format review.', 'style': 'Normal'}
        return {'kind': 'image', 'caption': text_transform(item.caption), 'image_png': b64encode(item.png).decode()}
    # A progress snapshot retains every already available section, including Claims.
    result['english_content'] = [encode(item, lambda text: '' if CYRILLIC.search(text) else text) for item in items]
    result['material_document'] = True
    result['english_translations'] = translations
    translated, published, processed, reported = 0, 0, 0, 0
    if on_status:
        on_status({'total': len(source_texts), 'processed': 0, 'included': 0})
    for index, item in enumerate(items):
        result['english_content'][index] = encode(item, transform)
        for passage in ([item] if isinstance(item, Text) else table_sources.get(id(item), [])):
            if passage.source and passage.source.get('block_id') in source_block_ids and (not CYRILLIC.search(passage.value) or translations.get(sha256(passage.value.encode()).hexdigest(), {}).get('english')):
                translated += 1
            if passage.source and passage.source.get('block_id') in source_block_ids:
                processed += 1
        result['coverage_report'] = {'source_passages': len(source_texts), 'included_passages': translated,
            'remaining_passages': len(source_texts) - translated, 'numeric_verification': 'ENFORCED'}
        if on_progress and translated >= published + 5:
            on_progress(deepcopy(result))
            published = translated
        if on_status and processed != reported:
            on_status({'total': len(source_texts), 'processed': processed, 'included': translated})
            reported = processed
    result['english_content'] = [item for item in result['english_content']
                                 if item['kind'] != 'text' or item['text'].strip()]
    from docx.image.image import Image
    from docx.image.exceptions import InvalidImageStreamError, UnexpectedEndOfFileError, UnrecognizedImageError
    for item in result['english_content']:
        if item['kind'] != 'image':
            continue
        try:
            Image.from_blob(b64decode(item['image_png'], validate=True))
        except (ValueError, InvalidImageStreamError, UnexpectedEndOfFileError, UnrecognizedImageError):
            item.clear()
            item.update(kind='text', style='Normal', text='A source figure requires format review. See the original source document.')
            result['issues'].append({'code': 'SOURCE_FIGURE_REVIEW_REQUIRED'})
    from backend.app.patent_final_checks import disclosure_gaps
    result['issues'].extend(disclosure_gaps(result))
    result['english_translations'] = translations
    result['material_document'] = True
    return result


def assemble_available(payload):
    """Render the saved English view using the original DOCX layout/verification."""
    from backend.app.patent_docx import Text, Grid, Figure, template, add_content, verify_content
    content = []
    for item in payload['english_content']:
        if item['kind'] == 'text':
            content.append(Text(item['text'], item['style']))
        elif item['kind'] == 'table':
            content.append(Grid(item['rows']))
        elif item['kind'] == 'image':
            content.append(Figure(item['caption'], b64decode(item['image_png'], validate=True)))
    doc = template('en', payload.get('document_title'))
    add_content(doc, content)
    stream = BytesIO()
    doc.save(stream)
    verify_content(Document(BytesIO(stream.getvalue())), content)
    return stream.getvalue()


def from_sources(sources, storage, *, checkpoint=lambda: None):
    """Build useful content immediately, independently of optional analysis jobs."""
    from backend.app.automatic_draft import generic_candidate
    from backend.app.parsing import parse_original
    from backend.app.parsing_types import FileSettings
    from backend.app.source_discovery import infer_plan
    from backend.app.sar import assay_context

    blobs, issues = [], []
    for source in sources:
        checkpoint()
        try:
            blobs.append((source, storage.read(source.storage_key, source.sha256, source.size)))
        except (Problem, OSError) as error:
            issues.append({'code': 'SOURCE_READ_FAILED', 'source_file_id': str(source.id), 'message': str(error)})
    try:
        plan = infer_plan([(source.original_name, blob) for source, blob in blobs], checkpoint)
    except Exception:
        plan = {'parsing': {'files': {}}, 'issues': [{'code': 'SOURCE_INTERPRETATION_REQUIRED'}]}
    issues.extend(plan['issues'])
    compounds, records, passages, index = [], [], [], {}
    for number, (source, blob) in enumerate(blobs, 1):
        checkpoint()
        try:
            config = FileSettings.model_validate(plan['parsing']['files'].get(source.original_name, {}))
            config = config.model_copy(update={'auto_extract': False, 'extract_facts': False})
            for ordinal, record in enumerate(parse_original(blob, source.original_name, config), 1):
                ref = {'source_file_id': str(source.id), 'evidence_id': f'{source.id}:{ordinal}'}
                identifier = record.normalized.get('identifier') or {}
                identity = (identifier.get('namespace'), str(identifier.get('value')))
                if record.kind == 'structure':
                    key = f'{source.id}:{ordinal}'
                    compounds.append({'compound_id': key, 'graph': record.normalized['canonical_isomeric_smiles'], 'sources': [ref]})
                    index.setdefault(identity, []).append(key)
                elif record.kind == 'table_row':
                    records.append((identity, record, ref))
                elif record.kind == 'diagnostic':
                    issues.append({'code': record.raw.get('code', 'SOURCE_PARSE_REVIEW_REQUIRED'), **ref})
            suffix = PurePosixPath(source.original_name).suffix.lower()
            if suffix == '.docx':
                from backend.app.full_disclosure import source_sections
                for section in source_sections(blob, source.original_name):
                    passages.append({'id': f'source-{number}-{len(passages)}', 'kind': 'source_disclosure',
                        'fact_ids': [], 'caption': f'Source document {number}', 'source_name': f'Source document {number}',
                        'items': section['items']})
            elif suffix in {'.txt', '.pdf'}:
                from backend.app.parse_documents import parse_document
                text = [r for r in parse_document(blob, suffix, False, None) if r.kind == 'document_text']
                passages.append({'id': f'source-{number}', 'kind': 'source_disclosure', 'fact_ids': [],
                    'caption': f'Source document {number}', 'source_name': f'Source document {number}',
                    'items': [{'kind': 'text', 'text': r.raw['text'], 'locator': r.locator} for r in text]})
                if not text:
                    issues.append({'code': 'SOURCE_TEXT_UNAVAILABLE', 'source_file_id': str(source.id)})
        except Exception as error:
            issues.append({'code': 'SOURCE_PARSE_REVIEW_REQUIRED', 'source_file_id': str(source.id), 'message': str(error)})
    observations = {}
    for identity, record, ref in records:
        targets = index.get(identity, []) if identity[1] != 'None' else []
        if len(targets) != 1:
            issues.append({'code': 'RESULT_LINK_REVIEW_REQUIRED', **ref})
            continue
        fields = record.normalized.get('fields', {})
        measurement = record.normalized.get('measurement') or {}
        observations.setdefault(targets[0], []).append({**ref, 'record_id': ref['evidence_id'],
            'assay': assay_context(fields), 'measurement': record.normalized.get('measurement'),
            'raw_value': fields.get('value'), 'raw_unit': measurement.get('normalized_unit') or fields.get('unit')})
    payload = generic_candidate(sources, {'compounds': compounds, 'observations': observations}, [], {})
    next(section['blocks'] for section in payload['sections'] if section['name'] == 'EXAMPLES').extend(passages)
    payload['issues'].extend(issues)
    checkpoint()
    return render_available(payload, checkpoint=checkpoint)
