"""Images (photos and scans): OCR through the Mac helper. An image is one page, p1."""
from __future__ import annotations

from . import Extraction, coverage
from .mac import Unavailable, run
from .pdf import pages_to_extraction

READER = {"name": "image", "version": 1, "helper": "Vision"}


def extract(path) -> Extraction:
    try:
        out = run("image", path)
    except Unavailable as e:
        return Extraction(coverage=coverage("unread", 0, 0, None, [str(e)]), extractor=READER)
    return pages_to_extraction(out, READER)
