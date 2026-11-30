"""Assembly stress test. Physical pagination requires a separate local renderer."""
from io import BytesIO
from time import perf_counter
import tracemalloc
import os
from pathlib import Path

from docx import Document

from backend.app.patent_docx import assemble_docx


def test_large_document_keeps_all_blocks(record_property):
    blocks = [{"id": f"stress-{index}", "kind": "prose", "fact_ids": [],
               "text": f"StartBlock{index} " + "Synthetic assembly workload. " * 600
                       + f" EndBlock{index}"} for index in range(200)]
    payload = {"claims": [], "sections": [{"name": "EXAMPLES", "blocks": blocks}]}
    tracemalloc.start()
    start = perf_counter()
    blob = assemble_docx(payload, "en")
    if target := os.environ.get("CHIMRAR_STRESS_DOCX"):
        Path(target).write_bytes(blob)
    elapsed = perf_counter() - start
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    document = Document(BytesIO(blob))
    texts = [paragraph.text for paragraph in document.paragraphs]
    assert texts[2:] == [block["text"] for block in blocks]
    record_property("blocks", len(blocks))
    record_property("elapsed_seconds", elapsed)
    record_property("python_peak_bytes", peak)
    record_property("docx_bytes", len(blob))
    record_property("rendered_page_count", "NOT_RUN: no local renderer")
