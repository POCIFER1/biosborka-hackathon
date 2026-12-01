from collections import defaultdict
from hashlib import sha256
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from backend.app.domain import Problem, StoragePort
from backend.app.patent_export_types import SynthesisExportIssue
from backend.app.patent_generation import selected_synthesis


def load_synthesis_export(
    manifest: dict, compound_ids: set[str], storage: StoragePort, checkpoint,
) -> dict:
    sources = {item["id"]: item for item in manifest["source_versions"]}
    links = [link for link in selected_synthesis(manifest, compound_ids)
             if "synthesis_stage" in link]
    paths_by_source = defaultdict(set)
    for link in links:
        paths_by_source[link["source_file_id"]].update(
            item["package_path"] for item in link["synthesis_stage"]["schemes"]
            if "package_path" in item
        )
    stages = {}
    media = {}
    for link in links:
        stage = link["synthesis_stage"]
        source_id = link["source_file_id"]
        origin = {
            "section": "EXAMPLES", "block_id": f"example:{link['target_id']}",
            "compound_id": link["target_id"], "record_id": link["record_id"],
            "evidence_id": link["evidence_id"], "source_file_id": source_id,
            "stage_label": stage["label"], "source_locator": stage["heading"]["locator"],
        }
        schemes = []
        for scheme in stage["schemes"]:
            checkpoint()
            location = {**origin, "source_locator": scheme["locator"],
                        "expected_sha256": scheme.get("export_sha256", scheme["sha256"])}
            try:
                if source_id not in media:
                    version = sources[source_id]
                    data = storage.read(version["storage_key"], version["sha256"], version["size"])
                    if data.startswith(b"%PDF-"):
                        media[source_id] = PdfReader(BytesIO(data), strict=True)
                    else:
                        with ZipFile(BytesIO(data)) as package:
                            media[source_id] = {
                                path: package.read(path)
                                for path in paths_by_source[source_id].intersection(package.namelist())
                            }
                if "page" in scheme["locator"]:
                    page = media[source_id].pages[scheme["locator"]["page"] - 1]
                    image = next(item.data for item in page.images
                                 if item.indirect_reference is not None
                                 and item.indirect_reference.idnum == scheme["object_number"]
                                 and item.indirect_reference.generation == scheme["object_generation"])
                    if "export_sha256" not in scheme:
                        raise ValueError("PDF scheme has no verified export representation")
                else:
                    image = media[source_id][scheme["package_path"]]
            except (BadZipFile, KeyError, OSError, Problem, PyPdfError, ValueError,
                    StopIteration, IndexError, TypeError) as exc:
                raise SynthesisExportIssue("SYNTHESIS_SCHEME_SOURCE_UNAVAILABLE",
                                           "Open the pinned source and verify the scheme.", location) from exc
            if sha256(image).hexdigest() != location["expected_sha256"]:
                raise SynthesisExportIssue("SYNTHESIS_SCHEME_CHECKSUM_MISMATCH",
                                           "Verify the scheme against the pinned source.", location)
            schemes.append((location, image))
        stages[f"synthesis:{link['record_id']}"] = (stage, origin, schemes)
    return stages
