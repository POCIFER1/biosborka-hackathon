"""Offline artifact audit independent of the production document parser.

This measures source inventory, not expert stage ground truth. Private output
belongs outside Git. Neither baseline nor reference is passed to a generator.
"""
import argparse
import json
import re
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile
from xml.etree import ElementTree as ET

from rdkit import Chem
from openpyxl import load_workbook

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
      "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}


def document_inventory(path, heading_pattern=None):
    with ZipFile(path) as package:
        root = ET.fromstring(package.read("word/document.xml"))
        rels = ET.fromstring(package.read("word/_rels/document.xml.rels"))
        targets = {item.attrib["Id"]: item.attrib["Target"] for item in rels
                   if item.attrib.get("TargetMode") != "External"}
        paragraphs, images = [], []
        for index, paragraph in enumerate(root.findall(".//w:body//w:p", NS), 1):
            text = "".join(item.text or "" for item in paragraph.findall(".//w:t", NS))
            if text.strip():
                paragraphs.append({"paragraph": index, "text_hash": sha256(text.encode()).hexdigest(),
                                   "characters": len(text), "compound_heading": bool(
                                       heading_pattern and re.fullmatch(heading_pattern, text.strip(), re.I))})
            for number, image in enumerate(paragraph.findall(".//a:blip", NS), 1):
                target = targets.get(image.attrib.get("{" + NS["r"] + "}embed"))
                if target:
                    name = target.lstrip("/") if target.startswith("/") else "word/" + target
                    images.append({"paragraph": index, "image": number,
                                   "sha256": sha256(package.read(name)).hexdigest()})
        return {"sha256": sha256(path.read_bytes()).hexdigest(), "paragraphs": paragraphs,
                "images": images, "image_occurrences": len(images),
                "unique_images": len({item["sha256"] for item in images}),
                "tables": len(root.findall(".//w:tbl", NS)),
                "compound_headings": sum(item["compound_heading"] for item in paragraphs)}


def write_review_queue(path, output, heading_pattern=None):
    """Prepare evidence for a human without inventing confirmed stage boundaries."""
    with ZipFile(path) as package:
        root = ET.fromstring(package.read("word/document.xml"))
        compound = None
        fragments = []
        for index, paragraph in enumerate(root.findall(".//w:body//w:p", NS), 1):
            text = "".join(item.text or "" for item in paragraph.findall(".//w:t", NS))
            if heading_pattern and (heading := re.fullmatch(heading_pattern, text.strip(), re.I)):
                compound = heading[1] if heading.groups() else heading[0]
            images = len(paragraph.findall(".//a:blip", NS))
            if text.strip() or images:
                fragments.append({"xml_paragraph": index, "compound_heading_context": compound,
                                  "raw_text": text, "image_occurrences": images,
                                  "status": "REVIEW_REQUIRED", "stage_id": None,
                                  "required_disclosure": None})
    result = {"source_sha256": sha256(path.read_bytes()).hexdigest(),
              "status": "PROPOSED_NOT_EXPERT_GROUND_TRUTH", "reviewer_id": None,
              "locator_semantics": "XML paragraph ordinal, including table cells",
              "fragments": fragments, "inventory": document_inventory(path, heading_pattern)}
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


def workbook_inventory(path):
    """Inventory cells without assuming assay names, columns, or header positions."""
    book = load_workbook(path, read_only=True, data_only=False)
    try:
        sheets = {}
        for sheet in book:
            cells = []
            for row in sheet.iter_rows():
                for cell in row:
                    if cell.value is not None:
                        cells.append({"cell": cell.coordinate, "data_type": cell.data_type,
                                      "value_hash": sha256(str(cell.value).encode()).hexdigest()})
            sheets[sheet.title] = {"populated_cells": len(cells), "cells": cells}
        return {"sha256": sha256(path.read_bytes()).hexdigest(), "sheets": sheets,
                "measurement_interpretation": "NOT_PERFORMED: requires project column mapping"}
    finally:
        book.close()


def audit(source, baseline, output, *, heading_pattern=None):
    if not source.is_dir():
        raise ValueError("Source directory does not exist")
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"mode": "INDEPENDENT_SOURCE_INVENTORY", "source": {}, "baseline": {},
              "stage_ground_truth": "BLOCKED: independent expert stage annotation required",
              "before_after_acceptance": "NOT_RUN", "expert_review_queues": {}}
    all_graphs = set()
    for path in sorted(source.iterdir()):
        if not path.is_file() or path.resolve() in {output.resolve(), baseline.resolve()}:
            continue
        suffix = path.suffix.lower()
        if suffix == ".docx":
            report["source"][path.name] = document_inventory(path, heading_pattern)
            queue = output.parent / (path.name + ".expert-review-queue.json")
            if queue.resolve() == path.resolve():
                raise ValueError("Review queue must not overwrite a source")
            write_review_queue(path, queue, heading_pattern)
            report["expert_review_queues"][path.name] = str(queue)
        elif suffix == ".sdf":
            molecules = list(Chem.SDMolSupplier(str(path), removeHs=False))
            graphs = [Chem.MolToSmiles(mol, isomericSmiles=True)
                      for mol in molecules if mol is not None]
            all_graphs.update(graphs)
            report["source"][path.name] = {"sha256": sha256(path.read_bytes()).hexdigest(),
                                         "records": len(molecules), "valid": len(graphs),
                                         "invalid": len(molecules) - len(graphs),
                                         "unique_graphs": len(set(graphs))}
        elif suffix == ".xlsx":
            report["source"][path.name] = workbook_inventory(path)
        else:
            report["source"][path.name] = {"sha256": sha256(path.read_bytes()).hexdigest(),
                                         "status": "UNSUPPORTED_INVENTORY_FORMAT"}
    report["unique_source_graphs"] = len(all_graphs)
    if baseline.exists():
        report["baseline"] = document_inventory(baseline, heading_pattern)
        report["baseline_basis"] = "SAVED_ARTIFACT_NOT_RERUN"
        source_images = {image["sha256"] for item in report["source"].values()
                         for image in item.get("images", [])}
        output_images = {image["sha256"] for image in report["baseline"]["images"]}
        report["source_schemes_in_baseline"] = {
            "unique_source_images": len(source_images),
            "preserved_exact_bytes": len(source_images & output_images),
            "unmatched_source_images": len(source_images - output_images),
            "note": "Exact-byte comparison cannot identify re-encoded images"}
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--heading-pattern", help="Optional compound heading regex; first group is its ID")
    args = parser.parse_args()
    audit(args.source, args.baseline, args.output, heading_pattern=args.heading_pattern)


if __name__ == "__main__":
    main()
