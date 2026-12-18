"""PDF: every page's text layer, or OCR where the layer is missing or short (through the Mac helper).

A page that has a text layer is also read by OCR, as the profile's `reading` says: when it shows a
picture (`pictures`, the default) or always (`every-page`). Both readings are kept: the text layer's
lines, then a line holding only OCR_MARK, then the OCR's. The text layer is exact where it exists;
the OCR reading holds what pictures show, in the order the page shows it.

Accurate OCR reads more than fast OCR on most pages, but on dense or stylized ones it can pass over
much of the text. A page with no usable text layer is read by the fast pass as well, and that reading
is kept after FAST_OCR_MARK when it holds clearly more (`keeps_fast`). An OCR reading that came from
the fast pass alone follows FAST_OCR_MARK on a page with a text layer, and is listed in the coverage.
"""
from __future__ import annotations

from collator.textfmt import FAST_OCR_MARK, OCR_MARK, Block, fallback_pages, guard_page_line  # noqa: F401  (fallback_pages for callers)

from . import Extraction, coverage, status_for
from .mac import Unavailable, run

READER = {"name": "pdf", "version": 2, "helper": "PDFKit and Vision"}

FAST_MORE = 1.5  # a fast reading kept beside a page's own holds half again as many visible characters
FAST_MORE_BY = 100  # and at least this many more


def keeps_fast(fast: str, own: str) -> bool:
    """Whether a page's fast reading holds clearly more than the page's own reading, by FAST_MORE and FAST_MORE_BY.
    Short of that, it is the same words read less carefully, and the page's own reading stands alone."""
    more, base = _visible(fast), _visible(own)
    return more >= base * FAST_MORE and more - base >= FAST_MORE_BY


def _visible(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def pages_to_extraction(out: dict, reader: dict) -> Extraction:
    if out.get("error"):
        return Extraction(coverage=coverage("failed", out.get("page_count", 0), 0, None, [out["error"]]), extractor=reader)
    blocks, with_text, methods, confidences, also_accurate, also_fast, kept = [], 0, {}, [], 0, 0, []
    for page in out["pages"]:
        lines = [guard_page_line(line) for line in page["text"].splitlines()]
        extra = page.get("also_ocr") or ""
        if extra.strip():
            is_fast_also = page.get("ocr_retry") == "fast"
            lines += [FAST_OCR_MARK if is_fast_also else OCR_MARK] + [guard_page_line(line) for line in extra.splitlines()]
            if is_fast_also:
                also_fast += 1
            else:
                also_accurate += 1
        quick = page.get("fast_ocr") or ""
        if quick.strip() and keeps_fast(quick, page["text"]):
            lines += [FAST_OCR_MARK] + [guard_page_line(line) for line in quick.splitlines()]
            kept.append(page["n"])
        blocks.append(Block("page", str(page["n"]), lines))
        if any(line.strip() for line in lines):
            with_text += 1
        methods[page["method"]] = methods.get(page["method"], 0) + 1
        if page["method"] == "ocr" and page.get("confidence") is not None:
            confidences.append(page["confidence"])
    total = out["page_count"]
    ocr = methods.get("ocr", 0)
    also = also_accurate + also_fast
    notes = []
    if ocr:
        mean = sum(confidences) / len(confidences) if confidences else None
        conf = f", mean confidence {mean:.2f}" if mean is not None else ""
        notes.append(f"OCR on {ocr} of {total} page{'s' if total != 1 else ''}{conf}; OCR text can hold errors")
    if also:
        if also_accurate and also_fast:
            mark_desc = f"{OCR_MARK} (or {FAST_OCR_MARK} where fast OCR was used)"
        elif also_fast:
            mark_desc = FAST_OCR_MARK
        else:
            mark_desc = OCR_MARK
        notes.append(f"{also} page{'s' if also != 1 else ''} with a text layer {'were' if also != 1 else 'was'} also read by OCR; "
                     f"on {'those pages' if also != 1 else 'that page'}, the lines after {mark_desc} are the OCR reading, which can hold errors")
    if total - with_text:
        notes.append(f"{total - with_text} page{'s' if total - with_text != 1 else ''} with no text found")
    fast = [p["n"] for p in out["pages"] if p.get("ocr_retry") == "fast"]
    missed = [p["n"] for p in out["pages"] if p.get("ocr_retry") == "skip"]
    if fast:
        notes.append("Accurate OCR did not return a reading; fast OCR was tried on pages " + ", ".join(map(str, fast)) + ". "
                     f"Their OCR text is the fast pass's, after {FAST_OCR_MARK} where the page has a text layer, and can "
                     "hold more errors: check the original.")
    if kept:
        notes.append(f"Fast OCR read clearly more than the page's own reading on page{'s' if len(kept) != 1 else ''} "
                     + ", ".join(map(str, kept)) + f"; it is kept after {FAST_OCR_MARK} and can hold more errors: check the original.")
    if missed:
        notes.append("Neither OCR pass returned a reading on pages " + ", ".join(map(str, missed))
                     + "; only native text, if any, was kept.")
    method = "ocr" if ocr and ocr == total else ("mixed" if (ocr or also or kept) else "text-layer")
    status = "partial" if missed and with_text else status_for(total, with_text)
    cov = coverage(status, total, with_text, method if with_text else None, notes)
    cov["ocr_pages"] = [page["n"] for page in out["pages"] if page["method"] == "ocr"]  # read wholly by OCR
    cov["fast_ocr_pages"] = fast
    cov["no_ocr_pages"] = missed
    cov["fast_kept_pages"] = kept  # a fast reading kept beside a page's own, after FAST_OCR_MARK
    return Extraction(blocks=blocks, coverage=cov, extractor=reader)


def extract(path, settings=None) -> Extraction:
    mode = (settings or {}).get("pdf_ocr", "pictures")
    reader = dict(READER, ocr=mode)
    try:
        out = run("pdf", path, options=("--ocr", mode))
    except Unavailable as e:
        return Extraction(coverage=coverage("unread", 0, 0, None, [str(e)]), extractor=reader)
    return pages_to_extraction(out, reader)
