#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Independent integrity checks for actual pdf_parse.py deliverables."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from harbor_case import contract_fields as official_contract_fields

REQUIRED_MAP_KEYS = {
    "document", "metadata", "blocks", "sections", "captions", "footnotes",
    "tables", "formulas", "figures", "references", "boundary", "run_status",
}
PROVENANCE_RE = re.compile(r"<!-- provenance: (\{[^\r\n]*\}) -->")
REQUIRED_PROVENANCE = {"block_id", "page", "bbox", "kind", "role", "column", "order", "source"}


def load_json(path, errors):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception as exc:
        errors.append("{}: {}".format(path, exc))
        return None


def verify(outdir, case_path=None, task_path=None):
    outdir = Path(outdir)
    errors = []
    for name in ("paper.md", "parse-map.json", "result.json"):
        if not (outdir / name).is_file():
            errors.append("missing artifact: {}".format(name))
    if errors:
        return errors
    try:
        paper = (outdir / "paper.md").read_text(encoding="utf-8")
    except Exception as exc:
        return ["paper.md is not readable UTF-8: {}".format(exc)]
    parse_map = load_json(outdir / "parse-map.json", errors)
    result = load_json(outdir / "result.json", errors)
    case = load_json(case_path, errors) if case_path else None
    if not isinstance(parse_map, dict) or not isinstance(result, dict):
        errors.append("parse-map.json and result.json must be JSON objects")
        return errors

    missing = sorted(REQUIRED_MAP_KEYS - set(parse_map))
    if missing:
        errors.append("parse-map missing keys: {}".format(missing))
    blocks = parse_map.get("blocks")
    if not isinstance(blocks, list):
        errors.append("blocks must be a list")
        return errors
    document, run_status = parse_map.get("document"), parse_map.get("run_status")
    if not isinstance(document, dict) or not isinstance(run_status, dict):
        errors.append("document and run_status must be objects")
        return errors

    by_id = {}
    for index, block in enumerate(blocks):
        prefix = "blocks[{}]".format(index)
        if not isinstance(block, dict):
            errors.append(prefix + " is not an object")
            continue
        required = {"block_id", "page", "bbox", "text", "kind", "role", "column",
                    "order", "include_in_paper", "source"}
        absent = required - set(block)
        if absent:
            errors.append("{} missing {}".format(prefix, sorted(absent)))
            continue
        identifier = block["block_id"]
        if not isinstance(identifier, str) or not identifier or identifier in by_id:
            errors.append("{} has missing/duplicate block_id {!r}".format(prefix, identifier))
        else:
            by_id[identifier] = block
        if not isinstance(block["text"], str):
            errors.append(prefix + ".text must be a string")
        if not isinstance(block["page"], int) or block["page"] < 1:
            errors.append(prefix + ".page must be a positive integer")
        bbox = block["bbox"]
        if not isinstance(bbox, list) or len(bbox) != 4 or not all(isinstance(value, (int, float)) for value in bbox):
            errors.append(prefix + ".bbox must contain four numbers")
        if not isinstance(block["order"], int) or block["order"] < 1:
            errors.append(prefix + ".order must be a positive integer")
        if block["include_in_paper"]:
            if block["kind"] != "body":
                errors.append(prefix + " non-body block cannot be included")
            if not block["text"]:
                errors.append(prefix + " included block has empty text")
        elif block["kind"] not in ("header", "footer") or not block.get("exclusion_reason"):
            errors.append(prefix + " excluded block lacks a repeated header/footer reason")

    markers = []
    for match in PROVENANCE_RE.finditer(paper):
        try:
            provenance = json.loads(match.group(1))
        except Exception as exc:
            errors.append("invalid provenance JSON at character {}: {}".format(match.start(), exc))
            continue
        markers.append((match, provenance))
    marker_ids = [item[1].get("block_id") for item in markers]
    if len(marker_ids) != len(set(marker_ids)):
        errors.append("duplicate provenance block_id in paper.md")
    expected = sorted((block for block in blocks if isinstance(block, dict) and block.get("include_in_paper")),
                      key=lambda block: block.get("order", 0))
    if marker_ids != [block.get("block_id") for block in expected]:
        errors.append("paper provenance sequence does not equal included reading-order blocks")
    for index, (match, provenance) in enumerate(markers):
        identifier = provenance.get("block_id")
        block = by_id.get(identifier)
        if block is None:
            errors.append("provenance references unknown block {!r}".format(identifier))
            continue
        absent = REQUIRED_PROVENANCE - set(provenance)
        if absent:
            errors.append("{} provenance missing {}".format(identifier, sorted(absent)))
        for key in REQUIRED_PROVENANCE & set(provenance):
            if provenance[key] != block.get(key):
                errors.append("{} provenance {} differs from parse-map".format(identifier, key))
        end = markers[index + 1][0].start() if index + 1 < len(markers) else len(paper)
        if paper[match.end():end] != "\n" + block["text"] + "\n\n":
            errors.append("{} text is missing, altered, duplicated, or has non-block content".format(identifier))

    coverage = document.get("coverage", {})
    if coverage.get("blocks_total") != len(blocks):
        errors.append("document.coverage.blocks_total mismatch")
    if coverage.get("blocks_emitted") != len(expected):
        errors.append("document.coverage.blocks_emitted mismatch")
    if coverage.get("emitted_character_coverage") != sum(len(block["text"]) for block in expected):
        errors.append("document.coverage.emitted_character_coverage mismatch")
    page_sizes = document.get("page_sizes")
    if not isinstance(page_sizes, dict) or document.get("page_count") != len(page_sizes):
        errors.append("document.page_count/page_sizes mismatch")
    for page in document.get("pages_with_text", []):
        if not any(block.get("page") == page and block.get("text", "").strip() for block in blocks):
            errors.append("pages_with_text contains unobserved page {}".format(page))
    ocr_pages = document.get("ocr", {}).get("pages", [])
    if sorted(ocr_pages) != sorted(document.get("textless_pages", [])):
        errors.append("OCR pages and textless_pages differ")
    reading_order = document.get("reading_order", [])
    expected_order = [block["block_id"] for block in sorted(blocks, key=lambda item: item.get("order") or 0)
                      if isinstance(block, dict) and "block_id" in block]
    if reading_order != expected_order:
        errors.append("document.reading_order does not match block order")

    def require_observed_text(item, label):
        source = by_id.get(item.get("block_id"))
        if source is None or item.get("text") != source.get("text"):
            errors.append(label + " text is not tied exactly to its observed source block")

    for section in parse_map.get("sections", []):
        source = by_id.get(section.get("block_id"))
        if source is None or section.get("title") != source.get("text"):
            errors.append("section title is not tied to its observed source block")
    for key in ("captions", "footnotes", "references"):
        for item in parse_map.get(key, []):
            require_observed_text(item, key[:-1])
    metadata = parse_map.get("metadata", {})
    title_source = by_id.get(metadata.get("title_block_id"))
    if metadata.get("title") is not None and (title_source is None or metadata["title"] != title_source.get("text")):
        errors.append("metadata.title is not its observed source block text")
    all_observed_text = "\n".join(block.get("text", "") for block in blocks)
    for key in ("doi", "authors_text"):
        if metadata.get(key) is not None and metadata[key] not in all_observed_text:
            errors.append("metadata.{} is absent from observed text".format(key))
    for affiliation in metadata.get("affiliations", []):
        require_observed_text(affiliation, "affiliation")
    abstract_ids = metadata.get("abstract_block_ids", [])
    if metadata.get("abstract") is not None:
        abstract_sources = [by_id.get(identifier) for identifier in abstract_ids]
        if not abstract_sources or any(source is None for source in abstract_sources):
            errors.append("metadata.abstract lacks observed source blocks")
        elif metadata["abstract"] not in "\n".join(source["text"] for source in abstract_sources):
            errors.append("metadata.abstract is absent from its observed source blocks")
    for formula in parse_map.get("formulas", []):
        source = by_id.get(formula.get("block_id"))
        if source is None or formula.get("text") not in source.get("text", ""):
            errors.append("formula text is not observed in its source block")
        if formula.get("latex") is not None and formula.get("latex_source") != "direct":
            errors.append("formula LaTeX lacks direct observed support")
    for key in ("tables", "figures"):
        for element in parse_map.get(key, []):
            caption_id = element.get("caption_block_id")
            if caption_id is not None:
                source = by_id.get(caption_id)
                if source is None or element.get("caption") != source.get("text"):
                    errors.append(key[:-1] + " caption is not tied to observed text")

    extraction_status = run_status.get("status")
    delivery_status = result.get("status")
    if extraction_status not in ("success", "partial", "failed"):
        errors.append("invalid parse-map run_status.status")
    if delivery_status not in ("success", "partial", "failed"):
        errors.append("invalid result.status")
    if delivery_status == "success" and extraction_status != "success":
        errors.append("successful delivery conflicts with partial/failed PDF extraction")
    if extraction_status == "success":
        if not expected or not any(block["text"].strip() for block in expected):
            errors.append("empty extraction cannot be marked success")
        if run_status.get("errors"):
            errors.append("run_status.errors is nonempty under extraction success")
        if ocr_pages:
            errors.append("OCR-unresolved pages cannot have successful extraction status")

    names = []
    expected_case_id = None
    if isinstance(case, dict):
        expected_case_id = str(case.get("case_id", case.get("id", "")))
        if result.get("case_id") != expected_case_id:
            errors.append("result.case_id differs from case.json")
        names = [name for name in official_contract_fields(case.get("output_contract"))
                 if isinstance(name, str) and name]
    if not result.get("case_id"):
        errors.append("result.case_id is missing or empty")
    for name in names:
        if name not in result:
            errors.append("result missing output_contract field {!r}".format(name))
    declared = result.get("output_contract_fields")
    if not isinstance(declared, list) or set(declared) != set(names):
        errors.append("result.output_contract_fields does not match the official contract")
    unresolved = result.get("unresolved_contract_fields", [])
    if not isinstance(unresolved, list):
        errors.append("result.unresolved_contract_fields must be a list")
        unresolved = []
    actual_null = [name for name in names if name in result and result[name] is None]
    if set(unresolved) != set(actual_null):
        errors.append("unresolved_contract_fields does not match null official fields")
    if delivery_status == "success":
        for name in names:
            if name in result and (result[name] is None or result[name] == ""):
                errors.append("success with unresolved empty contract field {!r}".format(name))
        if unresolved:
            errors.append("success conflicts with unresolved_contract_fields")
    if result.get("contract_complete") is not (not actual_null):
        errors.append("contract_complete conflicts with null official fields")

    # Finalize is part of delivery: verify its real artifact inventory, not just JSON keys.
    artifacts = result.get("artifacts")
    if not isinstance(artifacts, list):
        errors.append("result.artifacts is not finalized; run harbor_case.py finalize")
    else:
        artifact_names = set()
        for artifact in artifacts:
            if not isinstance(artifact, dict) or not isinstance(artifact.get("path"), str):
                errors.append("invalid artifact record")
                continue
            path = artifact["path"]
            artifact_names.add(path)
            candidate = outdir / path
            if not candidate.is_file() or candidate.resolve().parent != outdir.resolve() and outdir.resolve() not in candidate.resolve().parents:
                errors.append("artifact is missing or escapes output directory: {}".format(path))
                continue
            if artifact.get("sha256") != hashlib.sha256(candidate.read_bytes()).hexdigest():
                errors.append("artifact sha256 mismatch: {}".format(path))
        if not {"paper.md", "parse-map.json"}.issubset(artifact_names):
            errors.append("finalized artifacts must include paper.md and parse-map.json")

    sources = result.get("sources")
    if isinstance(sources, list):
        for source in sources:
            if isinstance(source, dict) and source.get("block_id") is not None:
                block = by_id.get(source["block_id"])
                if block is None:
                    errors.append("result source references unknown block_id")
                elif source.get("page") is not None and source["page"] != block["page"]:
                    errors.append("result source page differs from its block")
    if "uncertainty" not in result or "change_records" not in result:
        errors.append("result must retain uncertainty and change_records")

    if task_path and isinstance(document, dict):
        try:
            task_text = Path(task_path).read_text(encoding="utf-8-sig")
            actual_hash = hashlib.sha256(task_text.encode("utf-8")).hexdigest()
            if document.get("task_sha256") != actual_hash:
                errors.append("task_sha256 differs from actual task.md")
        except Exception as exc:
            errors.append("cannot verify task.md: {}".format(exc))
    if case_path and isinstance(result.get("input_provenance"), dict):
        actual_case_hash = hashlib.sha256(Path(case_path).read_bytes()).hexdigest()
        if result["input_provenance"].get("case_sha256") != actual_case_hash:
            errors.append("finalized input provenance case hash mismatch")
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify structure, exact block coverage, provenance, status and official contract")
    parser.add_argument("--outdir", required=True)
    parser.add_argument("--case", required=True, help="actual case.json")
    parser.add_argument("--task", help="actual task.md")
    args = parser.parse_args(argv)
    errors = verify(args.outdir, args.case, args.task)
    if errors:
        print("VERIFY FAIL ({} error(s))".format(len(errors)))
        for error in errors:
            print("- " + error)
        return 1
    print("VERIFY PASS: real artifacts, exact block coverage, provenance, honest status and official contract")
    return 0


if __name__ == "__main__":
    sys.exit(main())
