#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Parse an actual PDF into traceable Markdown and JSON, without installing packages.

pdftotext -bbox-layout is the default backend. PyMuPDF (fitz) is optional and
adds character/font data, native tables and an image inventory. No OCR is claimed.
"""

import argparse
import hashlib
import json
import re
import shutil
import statistics
import subprocess
import sys
import traceback
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from harbor_case import contract_fields as official_contract_fields

PARSE_MAP_KEYS = [
    "document", "metadata", "blocks", "sections", "captions", "footnotes",
    "tables", "formulas", "figures", "references", "boundary", "run_status",
]


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def as_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def clean_bbox(values):
    if values is None:
        return None
    return [round(as_float(value), 4) for value in values]


def block_id(page_number, ordinal):
    return "p{:04d}-b{:04d}".format(page_number, ordinal)


def fingerprint(text):
    """Comparison only; never replace observed text with this fingerprint."""
    return " ".join(text.split())


def file_sha256(path):
    if not path or not Path(path).is_file():
        return None
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def xml_bbox(element):
    keys = ("xMin", "yMin", "xMax", "yMax")
    if all(key in element.attrib for key in keys):
        return clean_bbox([element.attrib[key] for key in keys])
    return None


def parse_bbox_xhtml(payload):
    """Keep each observed word; only inter-word spaces/newlines are reconstructed."""
    root = ET.fromstring(payload)
    blocks = []
    page_sizes = {}
    pages = [node for node in root.iter() if local_name(node.tag) == "page"]
    for page_index, page in enumerate(pages):
        page_number = page_index + 1
        width = as_float(page.attrib.get("width"), 0)
        height = as_float(page.attrib.get("height"), 0)
        page_sizes[str(page_number)] = {"width": width, "height": height}
        ordinal = 0
        for xml_block in (node for node in page.iter() if local_name(node.tag) == "block"):
            lines = []
            for line in (node for node in xml_block.iter() if local_name(node.tag) == "line"):
                words = ["".join(word.itertext()) for word in line.iter()
                         if local_name(word.tag) == "word"]
                if words:
                    lines.append(" ".join(words))
            text = "\n".join(lines)
            if not text.strip():
                continue
            bbox = xml_bbox(xml_block)
            if bbox is None:
                boxes = [xml_bbox(node) for node in xml_block.iter()
                         if local_name(node.tag) == "line"]
                boxes = [box for box in boxes if box]
                if boxes:
                    bbox = [min(box[0] for box in boxes), min(box[1] for box in boxes),
                            max(box[2] for box in boxes), max(box[3] for box in boxes)]
            ordinal += 1
            blocks.append({
                "block_id": block_id(page_number, ordinal), "page": page_number,
                "bbox": bbox or [0.0, 0.0, 0.0, 0.0], "text": text,
                "font_sizes": [], "kind": "body", "role": "body", "column": None,
                "order": None, "include_in_paper": True, "exclusion_reason": None,
                "source": "pdftotext.bbox-layout",
            })
    return blocks, page_sizes


def extract_pdftotext(pdf_path, executable=None):
    executable = executable or shutil.which("pdftotext")
    if not executable:
        raise RuntimeError("pdftotext is not available on PATH")
    command = [executable, "-bbox-layout", "-enc", "UTF-8", str(pdf_path), "-"]
    completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               check=False, timeout=180)
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError("pdftotext exited {}: {}".format(completed.returncode, message))
    blocks, page_sizes = parse_bbox_xhtml(completed.stdout)
    return {
        "blocks": blocks, "tables": [], "figures": [], "page_sizes": page_sizes,
        "warnings": [
            "pdftotext fallback reconstructs inter-word spaces and line breaks; observed word text is unchanged",
            "native table-cell and embedded-image detection are unavailable with pdftotext; captions remain traceable text blocks",
        ],
        "errors": [], "backend": "pdftotext.bbox-layout", "table_backend": None,
    }


def extract_fitz(pdf_path):
    """Optional PyMuPDF backend; never installed by this Skill."""
    try:
        import fitz
    except ImportError:
        raise RuntimeError("optional PyMuPDF (fitz) is not installed")

    blocks, tables, figures = [], [], []
    page_sizes, warnings, errors = {}, [], []
    table_backend = None
    can_find_tables = True
    document = fitz.open(str(pdf_path))
    try:
        if getattr(document, "needs_pass", False):
            raise RuntimeError("encrypted PDF requires a password; no password was supplied")
        for page_index, page in enumerate(document):
            page_number = page_index + 1
            rect = page.rect
            page_sizes[str(page_number)] = {
                "width": round(float(rect.width), 4), "height": round(float(rect.height), 4),
            }
            try:
                raw = page.get_text("rawdict", sort=False)
                ordinal = 0
                for raw_block in raw.get("blocks", []):
                    if raw_block.get("type", 0) != 0:
                        continue
                    lines, font_sizes = [], []
                    for line in raw_block.get("lines", []):
                        characters = []
                        for span in line.get("spans", []):
                            if isinstance(span.get("size"), (int, float)):
                                font_sizes.append(float(span["size"]))
                            if span.get("chars") is not None:
                                characters.extend(char.get("c", "") for char in span["chars"])
                            elif isinstance(span.get("text"), str):
                                characters.append(span["text"])
                        lines.append("".join(characters))
                    text = "\n".join(lines)
                    if not text.strip():
                        continue
                    ordinal += 1
                    blocks.append({
                        "block_id": block_id(page_number, ordinal), "page": page_number,
                        "bbox": clean_bbox(raw_block.get("bbox", [0, 0, 0, 0])), "text": text,
                        "font_sizes": sorted(set(round(value, 3) for value in font_sizes)),
                        "kind": "body", "role": "body", "column": None, "order": None,
                        "include_in_paper": True, "exclusion_reason": None,
                        "source": "fitz.rawdict",
                    })
            except Exception as exc:
                errors.append("page {} text extraction failed: {}".format(page_number, exc))

            if can_find_tables:
                try:
                    finder = page.find_tables()
                    table_backend = "fitz.find_tables"
                    for table_index, table in enumerate(finder.tables, 1):
                        tables.append({
                            "table_id": "p{:04d}-t{:04d}".format(page_number, table_index),
                            "page": page_number, "bbox": clean_bbox(table.bbox),
                            "rows": table.extract(), "caption": None, "caption_block_id": None,
                            "source": "fitz.find_tables",
                        })
                except AttributeError:
                    can_find_tables = False
                    warnings.append("this PyMuPDF version has no find_tables; native tables were not detected")
                except Exception as exc:
                    warnings.append("page {} table extraction failed: {}".format(page_number, exc))
            try:
                image_ordinal = 0
                for image in page.get_images(full=True):
                    xref = image[0]
                    for rectangle in page.get_image_rects(xref):
                        image_ordinal += 1
                        figures.append({
                            "figure_id": "p{:04d}-f{:04d}".format(page_number, image_ordinal),
                            "page": page_number,
                            "bbox": clean_bbox([rectangle.x0, rectangle.y0, rectangle.x1, rectangle.y1]),
                            "caption": None, "caption_block_id": None,
                            "source": "fitz.get_images", "xref": xref,
                        })
            except Exception as exc:
                warnings.append("page {} image inventory failed: {}".format(page_number, exc))
    finally:
        document.close()
    return {
        "blocks": blocks, "tables": tables, "figures": figures, "page_sizes": page_sizes,
        "warnings": warnings, "errors": errors, "backend": "fitz.rawdict",
        "table_backend": table_backend,
    }


def parse_pdf(pdf_path, backend="auto"):
    """Prefer pdftotext; fitz is an optional fallback or explicit choice."""
    failures = []
    if backend in ("auto", "pdftotext"):
        executable = shutil.which("pdftotext")
        if executable:
            try:
                return extract_pdftotext(pdf_path, executable)
            except Exception as exc:
                if backend == "pdftotext":
                    raise
                failures.append("pdftotext: {}".format(exc))
        elif backend == "pdftotext":
            raise RuntimeError("pdftotext is not available on PATH")
        else:
            failures.append("pdftotext is not available on PATH")
    if backend in ("auto", "fitz"):
        try:
            extracted = extract_fitz(pdf_path)
            if failures:
                extracted["warnings"].insert(0, "; ".join(failures))
            return extracted
        except Exception as exc:
            if backend == "fitz":
                raise
            failures.append("fitz: {}".format(exc))
    raise RuntimeError("no usable PDF backend: " + "; ".join(failures))


def mark_repeated_headers_footers(blocks, page_sizes):
    candidates = {}
    for block in blocks:
        page_size = page_sizes.get(str(block["page"]), {})
        height = as_float(page_size.get("height"), 0)
        if height <= 0 or not block["bbox"]:
            continue
        region = None
        if block["bbox"][1] <= height * 0.12:
            region = "header"
        elif block["bbox"][3] >= height * 0.88:
            region = "footer"
        if region is None:
            continue
        key = (region, fingerprint(block["text"]))
        if key[1]:
            candidates.setdefault(key, []).append(block)
    repeated = []
    page_count = max(1, len(page_sizes))
    threshold = 2 if page_count <= 3 else max(2, (page_count + 1) // 2)
    for (region, key), occurrences in sorted(candidates.items()):
        pages = sorted(set(block["page"] for block in occurrences))
        if len(pages) < threshold:
            continue
        for block in occurrences:
            block.update({"kind": region, "role": region, "include_in_paper": False,
                          "exclusion_reason": "repeated_" + region, "column": None})
        repeated.append({
            "kind": region, "text": occurrences[0]["text"], "comparison_fingerprint": key,
            "pages": pages, "block_ids": [block["block_id"] for block in occurrences],
        })
    return repeated


def is_spanning(block, width, gutter=None):
    if not block["bbox"] or width <= 0:
        return False
    x0, _, x1, _ = block["bbox"]
    if x1 - x0 >= width * 0.72:
        return True
    return gutter is not None and x0 < gutter - width * 0.08 and x1 > gutter + width * 0.08


def column_geometry(page_blocks, width):
    candidates = [block for block in page_blocks if block["bbox"] and not is_spanning(block, width)]
    left = [block for block in candidates if block["bbox"][0] < width * 0.45 and
            (block["bbox"][0] + block["bbox"][2]) / 2 < width * 0.5]
    right = [block for block in candidates if block["bbox"][2] > width * 0.55 and
             (block["bbox"][0] + block["bbox"][2]) / 2 >= width * 0.5]
    if not left or not right or width <= 0:
        return None
    left_start = statistics.median(block["bbox"][0] for block in left)
    right_start = statistics.median(block["bbox"][0] for block in right)
    left_end = statistics.median(block["bbox"][2] for block in left)
    if right_start - left_start < width * 0.20 or right_start - left_end < width * 0.005:
        return None
    return (left_end + right_start) / 2


def order_two_columns(page_blocks, width, gutter):
    ordered, pending = [], []
    for block in sorted(page_blocks, key=lambda item: (item["bbox"][1], item["bbox"][0], item["block_id"])):
        if is_spanning(block, width, gutter):
            if pending:
                ordered.extend(sorted(pending, key=lambda item: (
                    item["column"], item["bbox"][1], item["bbox"][0], item["block_id"])))
                pending = []
            block["column"] = "span"
            ordered.append(block)
        else:
            center = (block["bbox"][0] + block["bbox"][2]) / 2
            block["column"] = 0 if center < gutter else 1
            pending.append(block)
    if pending:
        ordered.extend(sorted(pending, key=lambda item: (
            item["column"], item["bbox"][1], item["bbox"][0], item["block_id"])))
    return ordered


def analyze_layout(blocks, page_sizes):
    repeated = mark_repeated_headers_footers(blocks, page_sizes)
    ordered, column_report = [], {}
    for page_string in sorted(page_sizes, key=lambda value: int(value)):
        page_number = int(page_string)
        page_blocks = [block for block in blocks if block["page"] == page_number]
        headers = [block for block in page_blocks if block["kind"] == "header"]
        footers = [block for block in page_blocks if block["kind"] == "footer"]
        body = [block for block in page_blocks if block["kind"] == "body"]
        width = as_float(page_sizes[page_string].get("width"), 0)
        gutter = column_geometry(body, width) if body else None
        if gutter is None:
            body_ordered = sorted(body, key=lambda item: (item["bbox"][1], item["bbox"][0], item["block_id"]))
            for block in body_ordered:
                block["column"] = 0
            column_report[page_string] = {"columns": 1, "gutter_x": None}
        else:
            body_ordered = order_two_columns(body, width, gutter)
            column_report[page_string] = {"columns": 2, "gutter_x": round(gutter, 4)}
        ordered.extend(sorted(headers, key=lambda item: (item["bbox"][1], item["bbox"][0])))
        ordered.extend(body_ordered)
        ordered.extend(sorted(footers, key=lambda item: (item["bbox"][1], item["bbox"][0])))
    for index, block in enumerate(ordered, 1):
        block["order"] = index
    return repeated, column_report


def heading_level(text):
    stripped = text.strip()
    if not stripped or "\n" in stripped or len(stripped) > 180:
        return None
    known = {
        "abstract", "summary", "introduction", "background", "methods", "method",
        "materials and methods", "results", "discussion", "conclusion", "conclusions",
        "acknowledgements", "acknowledgments", "references", "reference",
        "摘要", "引言", "背景", "方法", "材料与方法", "结果", "讨论", "结论", "参考文献",
    }
    if stripped.lower().strip(":：") in known:
        return 1
    match = re.match(r"^(\d+(?:\.\d+)*)[\.、]?\s+\S", stripped)
    if match:
        return match.group(1).count(".") + 1
    if re.match(r"^第[一二三四五六七八九十百\d]+[章节]\s*\S*", stripped):
        return 1
    return None


def extract_metadata_and_sections(blocks):
    body = sorted((block for block in blocks if block["include_in_paper"]),
                  key=lambda block: block["order"])
    sections = []
    for block in body:
        level = heading_level(block["text"])
        if level is not None:
            sections.append({
                "section_id": "sec-{:04d}".format(len(sections) + 1), "title": block["text"],
                "level": level, "page": block["page"], "block_id": block["block_id"],
                "order": block["order"], "source": "observed_heading_text",
            })
    title = title_block_id = None
    first_page = [block for block in body if block["page"] == 1 and block["bbox"]]
    if first_page:
        sizes = [max(block["font_sizes"]) for block in first_page if block["font_sizes"]]
        candidates = first_page
        if sizes:
            prominent = [block for block in first_page if block["font_sizes"] and
                         max(block["font_sizes"]) >= max(sizes) - 0.25]
            if prominent:
                candidates = prominent
        candidates = [block for block in candidates if len(block["text"].strip()) >= 4 and
                      heading_level(block["text"]) is None]
        if candidates:
            chosen = sorted(candidates, key=lambda block: (block["bbox"][1], block["bbox"][0]))[0]
            title, title_block_id = chosen["text"], chosen["block_id"]

    authors, authors_text = [], None
    for block in first_page[:12]:
        match = re.search(r"(?:authors?|作者)\s*[:：]\s*([^\n]+)", block["text"], re.IGNORECASE)
        if match:
            authors_text = match.group(1)
            authors = [part.strip() for part in re.split(r"\s*(?:,|;|；|，|\band\b)\s*", authors_text)
                       if part.strip()]
            break
    affiliations = []
    affiliation_pattern = re.compile(r"\b(?:university|institute|laboratory|college|academy|hospital)\b|大学|研究院|研究所|实验室|学院|医院", re.IGNORECASE)
    for block in first_page:
        if affiliation_pattern.search(block["text"]):
            affiliations.append({"text": block["text"], "page": 1, "block_id": block["block_id"],
                                 "confidence": "candidate_from_observed_text"})

    observed_text = "\n".join(block["text"] for block in body)
    doi_match = re.search(r"10\.\d{4,9}/[^\s<>\"']+", observed_text, re.IGNORECASE)
    doi = doi_match.group(0).rstrip(".,;") if doi_match else None
    abstract, abstract_block_ids, keywords = None, [], []
    for index, block in enumerate(body):
        stripped = block["text"].strip()
        inline = re.match(r"^(?:abstract|摘要)\s*[:：]\s*(.+)$", stripped, re.IGNORECASE | re.DOTALL)
        if inline:
            abstract, abstract_block_ids = inline.group(1), [block["block_id"]]
        elif stripped.lower().strip(":：") in ("abstract", "摘要"):
            following = []
            for next_block in body[index + 1:]:
                if heading_level(next_block["text"]) is not None:
                    break
                following.append(next_block)
                if len(following) >= 4:
                    break
            if following:
                abstract = "\n".join(item["text"] for item in following)
                abstract_block_ids = [item["block_id"] for item in following]
        keyword_match = re.search(r"(?:keywords?|关键词)\s*[:：]\s*([^\n]+)", block["text"], re.IGNORECASE)
        if keyword_match:
            keywords = [part.strip() for part in re.split(r"[,;，；]", keyword_match.group(1)) if part.strip()]
    metadata = {
        "title": title, "title_block_id": title_block_id, "authors": authors,
        "authors_text": authors_text, "affiliations": affiliations, "doi": doi,
        "abstract": abstract, "abstract_block_ids": abstract_block_ids, "keywords": keywords,
        "source": "observed_page_text_only",
    }
    return metadata, sections


def extract_references(blocks, sections):
    reference_section = next((section for section in sections if
                              section["title"].strip().lower().strip(":：") in
                              ("references", "reference", "参考文献")), None)
    if reference_section is None:
        return []
    section_by_block = {section["block_id"]: section for section in sections}
    references = []
    for block in sorted(blocks, key=lambda item: item["order"] or 0):
        if not block["include_in_paper"] or block["order"] <= reference_section["order"]:
            continue
        following = section_by_block.get(block["block_id"])
        if following and following["level"] <= reference_section["level"]:
            break
        references.append({
            "reference_id": "ref-{:04d}".format(len(references) + 1), "text": block["text"],
            "page": block["page"], "block_id": block["block_id"], "granularity": "observed_block",
        })
    return references


def detect_captions_and_footnotes(blocks, page_sizes):
    captions, footnotes = [], []
    caption_pattern = re.compile(r"^(?:fig(?:ure)?\.?|table|图|表)\s*[A-Z]?\d+(?:[.．:：-]|\s)", re.IGNORECASE)
    footnote_pattern = re.compile(r"^(?:\[\d+\]|\d+[.)]|[*†‡§])\s+\S")
    for block in blocks:
        if not block["include_in_paper"]:
            continue
        stripped = block["text"].strip()
        if caption_pattern.match(stripped):
            block["role"] = "caption"
            captions.append({
                "caption_id": "caption-{:04d}".format(len(captions) + 1),
                "element": "table" if re.match(r"^(?:table|表)", stripped, re.IGNORECASE) else "figure",
                "text": block["text"], "page": block["page"], "block_id": block["block_id"],
                "detection": "observed_text_heuristic",
            })
            continue
        height = as_float(page_sizes.get(str(block["page"]), {}).get("height"), 0)
        near_bottom = height and block["bbox"] and block["bbox"][1] > height * 0.60
        if near_bottom and footnote_pattern.match(stripped):
            block["role"] = "footnote"
            footnotes.append({
                "footnote_id": "footnote-{:04d}".format(len(footnotes) + 1),
                "text": block["text"], "page": block["page"], "block_id": block["block_id"],
                "detection": "observed_text_heuristic",
            })
    return captions, footnotes


def link_captions(captions, tables, figures):
    for elements, element_kind in ((tables, "table"), (figures, "figure")):
        for element in elements:
            candidates = [caption for caption in captions if caption["element"] == element_kind and
                          caption["page"] == element["page"]]
            if not candidates or not element.get("bbox"):
                continue
            # A unique same-page caption is linked conservatively; never join across pages.
            if len(elements) == 1 and len(candidates) == 1:
                chosen = candidates[0]
                element["caption"] = chosen["text"]
                element["caption_block_id"] = chosen["block_id"]


def detect_formula_candidates(blocks):
    formulas = []
    for block in blocks:
        if not block["include_in_paper"]:
            continue
        for line in block["text"].split("\n"):
            stripped = line.strip()
            if not stripped or len(stripped) > 300:
                continue
            math_symbol = bool(re.search(r"[∑∫√≈≠≤≥±×÷∞∂∇]", stripped))
            equation = "=" in stripped and bool(re.search(r"[A-Za-z0-9\u0370-\u03ff\u4e00-\u9fff]", stripped))
            if math_symbol or equation:
                formulas.append({
                    "formula_id": "formula-{:04d}".format(len(formulas) + 1),
                    "page": block["page"], "block_id": block["block_id"], "bbox": block["bbox"],
                    "bbox_granularity": "block", "text": line, "latex": None,
                    "latex_source": None, "detection": "observed_text_heuristic",
                })
    return formulas


def render_paper(blocks, case_id):
    lines = ["<!-- generated from actual PDF by weekly-skill; case_id={}; excluded repeated headers/footers remain in parse-map.json -->".format(case_id), ""]
    for block in sorted(blocks, key=lambda item: item["order"] or 0):
        if not block["include_in_paper"]:
            continue
        provenance = {key: block[key] for key in
                      ("block_id", "page", "bbox", "kind", "role", "column", "order", "source")}
        lines.append("<!-- provenance: {} -->".format(
            json.dumps(provenance, ensure_ascii=False, separators=(",", ":"))))
        lines.extend([block["text"], ""])
    return "\n".join(lines) + "\n"


def emit_outputs(outdir, case, task_text, blocks, page_sizes, backend,
                 tables=None, figures=None, warnings=None, errors=None,
                 started_at=None, table_backend=None, pdf_path=None):
    """Write all three deliverables immediately; also used by synthetic selftest."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    tables, figures = tables or [], figures or []
    warnings, errors = list(warnings or []), list(errors or [])
    started_at = started_at or utc_now()
    case_id = str(case.get("case_id", case.get("id", ""))) if isinstance(case, dict) else ""

    repeated, column_report = analyze_layout(blocks, page_sizes)
    captions, footnotes = detect_captions_and_footnotes(blocks, page_sizes)
    link_captions(captions, tables, figures)
    metadata, sections = extract_metadata_and_sections(blocks)
    references = extract_references(blocks, sections)
    formulas = detect_formula_candidates(blocks)
    text_pages = sorted(set(block["page"] for block in blocks if block["text"].strip()))
    all_pages = sorted(int(page) for page in page_sizes)
    ocr_pages = [page for page in all_pages if page not in text_pages]
    included = [block for block in blocks if block["include_in_paper"]]
    omitted = [block for block in blocks if not block["include_in_paper"]]
    if not case_id:
        errors.append("case_id or id is missing from case.json")
    if not included:
        errors.append("no includable observed text blocks")
    if ocr_pages:
        warnings.append("pages without an observed text layer require OCR or manual review: {}".format(ocr_pages))
    if errors and not included:
        status = "failed"
    elif errors or ocr_pages:
        status = "partial"
    else:
        status = "success"

    pdf_hash = file_sha256(pdf_path)
    document = {
        "case_id": case_id, "pdf_name": Path(pdf_path).name if pdf_path else None,
        "pdf_sha256": pdf_hash, "backend": backend, "table_backend": table_backend,
        "page_count": len(page_sizes), "page_sizes": page_sizes,
        "pages_with_text": text_pages, "textless_pages": ocr_pages,
        "text_layer": {"detected": bool(text_pages), "pages": text_pages},
        "columns": column_report, "repeated_headers_footers": repeated,
        "reading_order": [block["block_id"] for block in sorted(blocks, key=lambda item: item["order"] or 0)],
        "ocr": {
            "required": bool(ocr_pages), "available": False, "used": False, "pages": ocr_pages,
            "reason": "no OCR engine is invoked; textless pages remain unresolved" if ocr_pages else None,
        },
        "coverage": {
            "blocks_total": len(blocks), "blocks_emitted": len(included),
            "repeated_blocks_omitted_from_paper": len(omitted),
            "emitted_character_coverage": sum(len(block["text"]) for block in included),
            "included_block_ratio": round(len(included) / len(blocks), 6) if blocks else 0.0,
            "all_included_blocks_have_provenance": True,
        },
        "task_sha256": hashlib.sha256(task_text.encode("utf-8")).hexdigest(),
    }
    run_status = {
        "status": status, "started_at": started_at, "finished_at": utc_now(),
        "backend": backend, "warnings": warnings, "errors": errors, "unresolved_pages": ocr_pages,
    }
    boundary = {
        "observed": "PDF block words/characters, page geometry, and optional native tables/images",
        "inferred": ["column grouping and reading order", "repeated header/footer classification",
                     "title/heading/caption/footnote/formula candidates", "nearby caption links"],
        "not_performed": ["OCR", "formula-to-LaTeX conversion", "unobserved metadata completion",
                          "table-cell completion", "cross-page table merging"],
        "limitations": [
            "metadata, sections, references, captions and footnotes come only from observed page text",
            "references retain observed block granularity",
            "empty tables/figures/formulas can mean absent, undetected, or unsupported by the backend",
            "complex/multi-column layouts and reconstructed whitespace require source-PDF review",
        ],
    }
    parse_map = {
        "document": document, "metadata": metadata, "blocks": blocks, "sections": sections,
        "captions": captions, "footnotes": footnotes, "tables": tables, "formulas": formulas,
        "figures": figures, "references": references, "boundary": boundary, "run_status": run_status,
    }
    (outdir / "paper.md").write_text(render_paper(blocks, case_id), encoding="utf-8")

    result = {
        "case_id": case_id, "status": status,
        "pipeline_status": "actual PDF parsed; task-specific contract fields still require completion",
        "paper_md": "paper.md", "parse_map": "parse-map.json",
        "artifacts": {"paper_md": "paper.md", "parse_map": "parse-map.json"},
        "sources": [
            {"type": "input_pdf", "path": document["pdf_name"], "sha256": pdf_hash},
            {"type": "block_sources", "path": "parse-map.json", "json_pointer": "/blocks"},
        ],
        "uncertainty": list(warnings), "change_records": [
            {"action": "parse_actual_pdf", "backend": backend, "at": utc_now()},
        ],
        "warnings": warnings, "errors": errors, "run_status": run_status,
    }
    fields = official_contract_fields(case.get("output_contract")) if isinstance(case, dict) else []
    fields = [field for field in fields if isinstance(field, str) and field]
    for name in fields:
        result.setdefault(name, None)
    unresolved = [name for name in fields if result.get(name) is None]
    result["case_id"] = case_id
    result["output_contract_fields"] = fields
    result["unresolved_contract_fields"] = unresolved
    result["contract_complete"] = not unresolved
    if unresolved and result["status"] == "success":
        result["status"] = "partial"
    write_json(outdir / "parse-map.json", parse_map)
    write_json(outdir / "result.json", result)
    return parse_map, result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Parse a real PDF into paper.md, parse-map.json and result.json")
    parser.add_argument("--pdf", required=True, help="actual PDF discovered under /input")
    parser.add_argument("--case", required=True, help="actual case.json")
    parser.add_argument("--task", required=True, help="actual task.md")
    parser.add_argument("--outdir", required=True, help="runtime output directory")
    parser.add_argument("--backend", choices=("auto", "pdftotext", "fitz"), default="auto")
    args = parser.parse_args(argv)
    started_at = utc_now()
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    case, task_text = {}, ""
    try:
        case = json.loads(Path(args.case).read_text(encoding="utf-8-sig"))
        if not isinstance(case, dict):
            raise ValueError("case.json must contain a JSON object")
        task_text = Path(args.task).read_text(encoding="utf-8-sig")
        pdf_path = Path(args.pdf)
        if not pdf_path.is_file() or pdf_path.suffix.lower() != ".pdf":
            raise FileNotFoundError("actual PDF not found: {}".format(pdf_path))
        extracted = parse_pdf(pdf_path, args.backend)
        parse_map, result = emit_outputs(
            outdir=outdir, case=case, task_text=task_text, blocks=extracted["blocks"],
            page_sizes=extracted["page_sizes"], backend=extracted["backend"],
            tables=extracted["tables"], figures=extracted["figures"],
            warnings=extracted["warnings"], errors=extracted["errors"],
            started_at=started_at, table_backend=extracted["table_backend"], pdf_path=pdf_path,
        )
    except Exception as exc:
        error = "{}: {}".format(type(exc).__name__, exc)
        emit_outputs(outdir=outdir, case=case, task_text=task_text, blocks=[], page_sizes={},
                     backend="unavailable", warnings=[], errors=[error, traceback.format_exc()],
                     started_at=started_at, pdf_path=args.pdf)
        print("pdf_parse: FAILED: {}".format(error), file=sys.stderr)
        return 1
    print("pdf_parse: extraction={} delivery={}: {} block(s), {} page(s), output={}".format(
        parse_map["run_status"]["status"], result["status"], len(parse_map["blocks"]),
        parse_map["document"]["page_count"], outdir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
