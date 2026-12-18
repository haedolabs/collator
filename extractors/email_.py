"""Email: one message (.eml) or a mailbox (.mbox). Each message is a block of its headers and body.

Attachments, including forwarded messages, are taken in as sources of their own, each pointing back
to the message it came from.
"""
from __future__ import annotations

import codecs
import email
import mailbox
import re
from email import policy
from html.parser import HTMLParser
from pathlib import Path

from collator.textfmt import Block

from . import Attachment, Extraction, coverage, status_for

READER = {"name": "email", "version": 1}
HEADERS = ("Date", "From", "To", "Cc", "Subject", "Message-ID")


class _HTMLText(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote", "pre"}
    HIDDEN = {"script", "style", "head"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN:
            self.hidden += 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.HIDDEN and self.hidden:
            self.hidden -= 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)

    def lines(self):
        out, blank = [], False
        for raw in "".join(self.parts).split("\n"):
            line = re.sub(r"[ \t ]+", " ", raw).strip()
            if not line:
                if out and not blank:
                    out.append("")
                blank = True
            else:
                out.append(line)
                blank = False
        return out


def _size(n: int) -> str:
    return f"{n} bytes" if n < 1024 else f"{n // 1024} KB"


def _one_line(v) -> str:
    return re.sub(r"\s+", " ", str(v)).strip()


def _header(msg, name):
    try:
        v = msg.get(name)
    except Exception:
        return "(unreadable header)"
    return _one_line(v) if v is not None else None


def _decoded_text(part) -> str:
    try:
        return part.get_content()
    except Exception:
        payload = part.get_payload(decode=True) or b""
        charset = part.get_content_charset() or "utf-8"
        try:
            codecs.lookup(charset)
        except LookupError:
            charset = "utf-8"
        return payload.decode(charset, errors="replace")


def _body(msg):
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
    except Exception:
        part = None
    if part is None:
        return None, []
    content = _decoded_text(part)
    if part.get_content_type() == "text/html":
        h = _HTMLText()
        h.feed(content)
        h.close()
        return part, h.lines()
    return part, content.splitlines()


def _parts(part):
    """Leaf parts in order, without descending into forwarded messages."""
    if part.get_content_type() == "message/rfc822":
        yield part
        return
    if part.is_multipart():
        for sub in part.get_payload():
            yield from _parts(sub)
    else:
        yield part


def _attachments(msg, body_part, place):
    out = []
    for i, part in enumerate(_parts(msg), 1):
        if part is body_part or part is msg:
            continue
        ctype = part.get_content_type()
        name = part.get_filename()
        try:
            if ctype == "message/rfc822":
                inner = part.get_payload()
                inner = inner[0] if isinstance(inner, list) and inner else inner
                data = inner.as_bytes() if hasattr(inner, "as_bytes") else b""
                name = Path(name).name if name else f"forwarded-message-{i}.eml"
                if not name.lower().endswith(".eml"):
                    name += ".eml"
            elif name or part.get_content_disposition() == "attachment":
                data = part.get_payload(decode=True) or b""
                name = Path(name).name if name else f"attachment-{i}"
            else:
                continue
        except Exception:
            continue
        if data:
            out.append(Attachment(name[:200] or f"attachment-{i}", data, place))
    return out


def _message_block(msg, k: int):
    place = f"m{k}"
    lines = []
    for h in HEADERS:
        v = _header(msg, h)
        if v:
            lines.append(f"{h}: {v}")
    body_part, body = _body(msg)
    atts = _attachments(msg, body_part, place)
    if atts:
        lines.append("Attachments: " + "; ".join(f"{a.name} ({_size(len(a.data))})" for a in atts))
    lines.append("")
    lines.extend(body)
    has_text = any(line.strip() for line in body)
    return Block("message", str(k), lines), atts, has_text


def extract_eml(path) -> Extraction:
    with open(path, "rb") as f:
        msg = email.message_from_binary_file(f, policy=policy.default)
    block, atts, has_text = _message_block(msg, 1)
    notes = [] if has_text else ["the message has no text body"]
    if atts:
        notes.append(f"{len(atts)} attachment{'s' if len(atts) != 1 else ''} taken in as sources")
    return Extraction(
        blocks=[block],
        coverage=coverage(status_for(1, 1 if has_text else 0), 1, 1 if has_text else 0, "email", notes),
        attachments=atts,
        extractor=READER,
    )


def extract_mbox(path) -> Extraction:
    mb = mailbox.mbox(str(path), create=False)
    blocks, atts, with_text, n, unreadable = [], [], 0, 0, 0
    try:
        for key in mb.iterkeys():
            n += 1
            try:
                msg = email.message_from_bytes(mb.get_bytes(key), policy=policy.default)
                block, a, has_text = _message_block(msg, n)
            except Exception as e:
                block, a, has_text = Block("message", str(n), [f"(this message could not be read: {type(e).__name__})"]), [], False
                unreadable += 1
            blocks.append(block)
            atts.extend(a)
            with_text += 1 if has_text else 0
    finally:
        mb.close()
    notes = []
    if n and with_text < n:
        notes.append(f"{n - with_text} of {n} messages have no text body")
    if unreadable:
        notes.append(f"{unreadable} messages could not be read")
    if atts:
        notes.append(f"{len(atts)} attachments taken in as sources")
    return Extraction(
        blocks=blocks,
        coverage=coverage(status_for(n, with_text), n, with_text, "email", notes),
        attachments=atts,
        extractor=READER,
    )
