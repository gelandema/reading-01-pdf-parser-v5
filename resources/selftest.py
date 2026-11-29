#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Executable positive/negative tests using a temporary SYNTHETIC real PDF."""

import copy
import json
import sys
import tempfile
from pathlib import Path

RESOURCES = Path(__file__).resolve().parent
sys.path.insert(0, str(RESOURCES))
import harbor_case  # noqa: E402
import pdf_parse  # noqa: E402
import verify_parse  # noqa: E402

CASE_FILE = RESOURCES / "examples" / "synthetic_case.json"
TASK_FILE = RESOURCES / "examples" / "synthetic_task.md"


def pdf_text(x, y, size, text, bold=False):
    font = "F2" if bold else "F1"
    safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return "BT /{} {} Tf 1 0 0 1 {} {} Tm ({}) Tj ET\n".format(font, size, x, y, safe)


def make_synthetic_pdf(path):
    """Build a tiny two-page PDF with stdlib bytes; this is not a case fixture answer."""
    pages = []
    for page in (1, 2):
        content = pdf_text(230, 780, 9, "ACME JOURNAL")
        if page == 1:
            content += pdf_text(50, 730, 18, "Synthetic Column Study", bold=True)
            rows = [(670, "Left first.", "Right first."),
                    (610, "Left second = alpha + beta.", "Right second.")]
        else:
            rows = [(700, "Page two left.", "Page two right."),
                    (645, "Page two left again.", "Page two right again.")]
        for y, left, right in rows:
            # Deliberately draw right before left: extraction must use geometry, not stream order.
            content += pdf_text(330, y, 10, right)
            content += pdf_text(50, y, 10, left)
        content += pdf_text(250, 15, 9, "Example Press")
        pages.append(content.encode("ascii"))

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [5 0 R 7 0 R] /Count 2 >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents 6 0 R >>",
        b"", b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents 8 0 R >>",
        b"",
    ]
    objects[5] = b"<< /Length " + str(len(pages[0])).encode("ascii") + b" >>\nstream\n" + pages[0] + b"endstream"
    objects[7] = b"<< /Length " + str(len(pages[1])).encode("ascii") + b" >>\nstream\n" + pages[1] + b"endstream"
    payload = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(payload))
        payload.extend("{} 0 obj\n".format(index).encode("ascii"))
        payload.extend(obj)
        payload.extend(b"\nendobj\n")
    xref = len(payload)
    payload.extend("xref\n0 {}\n".format(len(objects) + 1).encode("ascii"))
    payload.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        payload.extend("{:010d} 00000 n \n".format(offset).encode("ascii"))
    payload.extend("trailer\n<< /Size {} /Root 1 0 R >>\nstartxref\n{}\n%%EOF\n".format(
        len(objects) + 1, xref).encode("ascii"))
    Path(path).write_bytes(payload)


def main():
    checks = 0

    def check(condition, message):
        nonlocal checks
        checks += 1
        if not condition:
            raise AssertionError(message)
        print("ok {:02d} - {}".format(checks, message))

    with tempfile.TemporaryDirectory(prefix=".selftest-", dir=str(RESOURCES)) as temporary:
        root = Path(temporary)
        input_dir, outdir = root / "input", root / "output"
        input_dir.mkdir()
        pdf_path = input_dir / "synthetic.pdf"
        make_synthetic_pdf(pdf_path)
        case_path = input_dir / "case.json"
        task_path = input_dir / "task.md"
        case_path.write_bytes(CASE_FILE.read_bytes())
        task_path.write_bytes(TASK_FILE.read_bytes())
        case = json.loads(case_path.read_text(encoding="utf-8"))

        context_path = root / "work" / "context.json"
        harbor_case.inspect(case_path, task_path, context_path)
        context = json.loads(context_path.read_text(encoding="utf-8"))
        check(context["case_id"] == "synthetic-two-column" and
              context["output_contract_fields"] == ["title", "page_count", "paper_md", "parse_map"],
              "official inspect reads actual case, task and contract")
        check(any(item["relative_path"] == "synthetic.pdf" for item in context["input_files"]),
              "official inspect inventories the real synthetic PDF")

        return_code = pdf_parse.main(["--pdf", str(pdf_path), "--case", str(case_path),
                                      "--task", str(task_path), "--outdir", str(outdir)])
        check(return_code == 0, "real PDF parser CLI completes")
        check(all((outdir / name).is_file() for name in ("paper.md", "parse-map.json", "result.json")),
              "all three deliverables are written before verification")
        parse_map = json.loads((outdir / "parse-map.json").read_text(encoding="utf-8"))
        result = json.loads((outdir / "result.json").read_text(encoding="utf-8"))
        check(parse_map["document"]["backend"] in ("pdftotext.bbox-layout", "fitz.rawdict") and
              parse_map["document"]["pdf_sha256"], "output proves an actual available PDF backend parsed the file")
        check(parse_map["document"]["page_count"] == 2 and
              parse_map["document"]["ocr"]["pages"] == [], "two text-layer pages have no OCR gap")

        body = sorted((block for block in parse_map["blocks"] if block["include_in_paper"]),
                      key=lambda block: block["order"])
        texts = [block["text"] for block in body]
        check(texts == ["Synthetic Column Study", "Left first.", "Left second = alpha + beta.",
                        "Right first.", "Right second.", "Page two left.", "Page two left again.",
                        "Page two right.", "Page two right again."],
              "two pages are reordered left column then right column despite PDF stream order")
        check(all(parse_map["document"]["columns"][str(page)]["columns"] == 2 for page in (1, 2)),
              "both real PDF pages are detected as two-column")
        omitted = [block for block in parse_map["blocks"] if not block["include_in_paper"]]
        paper = (outdir / "paper.md").read_text(encoding="utf-8")
        check(len(omitted) == 4 and {block["kind"] for block in omitted} == {"header", "footer"} and
              "ACME JOURNAL" not in paper and "Example Press" not in paper,
              "repeated headers/footers are retained in map but excluded from paper")
        check(paper.count("<!-- provenance:") == 9 and
              all(block["bbox"] and block["page"] >= 1 for block in body),
              "every emitted block has exact page/bbox provenance")
        check(parse_map["metadata"]["title"] == "Synthetic Column Study" and
              parse_map["formulas"][0]["latex"] is None,
              "observed title and formula candidates do not invent LaTeX")
        check(result["status"] == "partial" and set(result["unresolved_contract_fields"]) ==
              {"title", "page_count"}, "unfilled official fields are honestly partial before task completion")

        # This is the small task-specific completion step an Agent performs, not a prepared case answer.
        result["title"] = parse_map["metadata"]["title"]
        result["page_count"] = parse_map["document"]["page_count"]
        result["status"] = "success"
        result["sources"].append({"type": "observed_block", "block_id": parse_map["metadata"]["title_block_id"],
                                  "page": 1, "excerpt": result["title"]})
        result["change_records"].append({"action": "complete_synthetic_task_fields", "source": "parse-map.json"})
        pdf_parse.write_json(outdir / "result.json", result)
        check(harbor_case.finalize(case_path, task_path, outdir) == 0,
              "official finalize binds artifacts and completes the actual contract")
        errors = verify_parse.verify(outdir, case_path, task_path)
        check(errors == [], "positive end-to-end output passes independent verification")

        # Negative: erasing a required value while claiming success must fail.
        finalized = json.loads((outdir / "result.json").read_text(encoding="utf-8"))
        finalized["title"] = None
        finalized["status"] = "success"
        finalized["unresolved_contract_fields"] = []
        finalized["contract_complete"] = True
        pdf_parse.write_json(outdir / "result.json", finalized)
        negative_errors = verify_parse.verify(outdir, case_path, task_path)
        check(any("unresolved empty contract field 'title'" in error for error in negative_errors) and
              any("unresolved_contract_fields" in error for error in negative_errors),
              "negative test rejects a null official field falsely marked successful")

        # Negative: the original Harbor adapter must reject case identity mismatch.
        finalized["case_id"] = "wrong-case"
        pdf_parse.write_json(outdir / "result.json", finalized)
        try:
            harbor_case.finalize(case_path, task_path, outdir)
        except ValueError:
            mismatch_rejected = True
        else:
            mismatch_rejected = False
        check(mismatch_rejected, "negative test rejects case_id mismatch in official finalize")

        # OCR-gap behavior: retain usable page 1 but never claim page 2 was read.
        ocr_dir = root / "ocr-output"
        ocr_case = {"case_id": "synthetic-ocr-gap", "output_contract": []}
        page_one_blocks = [copy.deepcopy(block) for block in parse_map["blocks"] if block["page"] == 1]
        ocr_map, ocr_result = pdf_parse.emit_outputs(
            ocr_dir, ocr_case, "SYNTHETIC OCR gap", page_one_blocks,
            {"1": {"width": 600.0, "height": 800.0}, "2": {"width": 600.0, "height": 800.0}},
            backend="synthetic.ocr-gap", started_at="2026-01-01T00:00:00+00:00")
        check(ocr_result["status"] == "partial" and ocr_map["document"]["ocr"]["pages"] == [2] and
              not ocr_map["document"]["ocr"]["used"], "textless page is an explicit unresolved OCR gap, not silent success")

    print("SELFTEST PASS: {} checks; real synthetic PDF positive, two negative tests, OCR gap; temporary files removed".format(checks))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("SELFTEST FAIL: {}: {}".format(type(exc).__name__, exc), file=sys.stderr)
        raise
