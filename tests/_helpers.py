"""Made-up files for the tests. Nothing here comes from a real matter."""
from __future__ import annotations

import mailbox
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from email.message import EmailMessage
from pathlib import Path
from xml.sax.saxutils import escape

PROFILES = ("court-matter", "research-archive")
SPECIMENS = Path(__file__).resolve().parent / "packages" / "specimens"  # a package that labels, sorts, and fences photos
CASH_BOOK = Path(__file__).resolve().parent / "packages" / "cash-book"  # a package of entries, reports, and report comparison
GROWTH_RINGS = Path(__file__).resolve().parent / "addons" / "growth-rings"  # an add-on that counts rings in photos

# The tests run as the person on invented records. Boundary tests set the relevant assistant marker themselves.
for _mark in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "OPENCODE_SESSION_ID", "COLLATOR_ASSISTANT", "EE_ASSISTANT"):
    os.environ.pop(_mark, None)


def fence_for_index(profile) -> str:
    """A fence label in this profile that keeps its sources out of the index."""
    return next(label for label, spec in profile.fences.items() if "index" in spec["keeps_out"])


class TempCache:
    """Points Collator's cache at a temporary folder, keeping the built Mac helper where it is."""

    def __enter__(self):
        from collator.workspace import cache_root

        self.real_bin = str(cache_root() / "bin")
        self.dir = tempfile.mkdtemp(prefix="ee-cache-")
        self.saved = {k: os.environ.get(k) for k in
                      ("COLLATOR_CACHE_DIR", "COLLATOR_HELPER_DIR", "COLLATOR_CONFIG_DIR", "COLLATOR_IMAGE_LIBRARY")}
        os.environ["COLLATOR_HELPER_DIR"] = os.environ.get("COLLATOR_HELPER_DIR") or self.real_bin
        os.environ["COLLATOR_CACHE_DIR"] = self.dir
        os.environ["COLLATOR_CONFIG_DIR"] = str(Path(self.dir) / "config")
        os.environ["COLLATOR_IMAGE_LIBRARY"] = str(Path(self.dir) / "public-images")
        return self

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.dir, ignore_errors=True)


def jpeg_size(data: bytes):
    """(width, height, components) of a JPEG, read from its frame header."""
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            height = int.from_bytes(data[i + 5:i + 7], "big")
            width = int.from_bytes(data[i + 7:i + 9], "big")
            return width, height, data[i + 9]
        i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    raise ValueError("no JPEG frame header")


def make_pdf(path, pages, font_size=14, picture=None) -> Path:
    """A small, valid PDF with a text layer: one list of lines per page, in Helvetica. `picture` is
    (JPEG bytes, (x, y, width, height) in points): a picture drawn on the first page, as a screenshot
    pasted into a typed document."""

    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    n = len(pages)
    page_ids = [4 + 2 * i for i in range(n)]
    content_ids = [5 + 2 * i for i in range(n)]
    objects = {
        1: "<< /Type /Catalog /Pages 2 0 R >>",
        2: "<< /Type /Pages /Kids [" + " ".join(f"{p} 0 R" for p in page_ids) + f"] /Count {n} >>",
        3: "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    }
    image_id = 4 + 2 * n
    if picture:
        jpeg, _ = picture
        w, h, comps = jpeg_size(jpeg)
        space = {1: "/DeviceGray", 3: "/DeviceRGB", 4: "/DeviceCMYK"}[comps]
        objects[image_id] = (f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace {space} "
                             f"/BitsPerComponent 8 /Filter /DCTDecode /Length {len(jpeg)} >>\nstream\n"
                             + jpeg.decode("latin-1") + "\nendstream")
    for i, lines in enumerate(pages):
        ops = ["BT", f"/F1 {font_size} Tf", f"{font_size * 1.4:.1f} TL", "72 720 Td"]
        for j, line in enumerate(lines):
            ops.append(("" if j == 0 else "T* ") + f"({esc(line)}) Tj")
        ops.append("ET")
        xobject = ""
        if picture and i == 0:
            x, y, pw, ph = picture[1]
            ops.append(f"q {pw} 0 0 {ph} {x} {y} cm /Im1 Do Q")
            xobject = f" /XObject << /Im1 {image_id} 0 R >>"
        stream = "\n".join(ops)
        objects[content_ids[i]] = f"<< /Length {len(stream.encode('latin-1'))} >>\nstream\n{stream}\nendstream"
        objects[page_ids[i]] = (
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >>{xobject} >> /Contents {content_ids[i]} 0 R >>"
        )
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = {}
    for num in sorted(objects):
        offsets[num] = len(out)
        out += f"{num} 0 obj\n{objects[num]}\nendobj\n".encode("latin-1")
    xref = len(out)
    size = max(objects) + 1
    out += f"xref\n0 {size}\n".encode()
    out += b"0000000000 65535 f \n"
    for num in range(1, size):
        out += f"{offsets[num]:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path = Path(path)
    path.write_bytes(bytes(out))
    return path


def can_rasterize() -> bool:
    return sys.platform == "darwin" and shutil.which("sips") is not None


def make_scan(pdf_path, out_pdf, png_path=None) -> Path:
    """An image-only PDF, as a scanner makes: the PDF's first page drawn to a picture, then wrapped in a PDF."""
    png = Path(png_path or str(out_pdf) + ".png")
    subprocess.run(["sips", "-s", "format", "png", str(pdf_path), "--out", str(png)], check=True, capture_output=True)
    subprocess.run(["sips", "-s", "format", "pdf", str(png), "--out", str(out_pdf)], check=True, capture_output=True)
    return Path(out_pdf)


def make_docx(path, paragraphs, deleted=None) -> Path:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f'<w:p><w:r><w:t xml:space="preserve">{escape(p)}</w:t></w:r></w:p>' for p in paragraphs)
    if deleted:
        body += f'<w:p><w:del><w:r><w:delText>{escape(deleted)}</w:delText></w:r></w:del><w:r><w:t>kept words</w:t></w:r></w:p>'
    doc = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{w}"><w:body>{body}</w:body></w:document>'
    )
    types = (
        '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", types)
        z.writestr("word/document.xml", doc)
    return Path(path)


def make_eml(path, subject="Pickup on Friday", body="The pickup moved to 5 pm on Friday.", attachment=None) -> Path:
    msg = EmailMessage()
    msg["From"] = "Pat Example <pat@example.test>"
    msg["To"] = "Sam Example <sam@example.test>"
    msg["Date"] = "Mon, 02 Mar 2026 09:15:00 -0600"
    msg["Subject"] = subject
    msg["Message-ID"] = "<made-up-1@example.test>"
    msg.set_content(body)
    if attachment:
        name, data = attachment
        msg.add_attachment(data, maintype="text", subtype="plain", filename=name)
    Path(path).write_bytes(bytes(msg))
    return Path(path)


def make_test_tsa(folder):
    """A made-up time-stamping authority on this computer, built with OpenSSL, so tests send nothing out.

    Returns (transport, CA certificate, TSA certificate), or None when OpenSSL 1.1, 3, or 4 is not installed.
    """
    from collator.timestamp import openssl

    exe = openssl()
    if exe is None:
        return None
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)

    def run(*args):
        subprocess.run([exe, *args], check=True, capture_output=True, cwd=folder)

    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.crt", "-days", "2",
        "-subj", "/CN=Made-up test CA", "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    run("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "tsa.key", "-out", "tsa.csr", "-subj", "/CN=Made-up test TSA")
    (folder / "ext.cnf").write_text("extendedKeyUsage=critical,timeStamping\nbasicConstraints=CA:FALSE\nkeyUsage=critical,digitalSignature\n")
    run("x509", "-req", "-in", "tsa.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial", "-out", "tsa.crt",
        "-days", "2", "-extfile", "ext.cnf")
    (folder / "serial").write_text("01\n")
    (folder / "tsa.cnf").write_text(
        "[ tsa ]\ndefault_tsa = tsa1\n[ tsa1 ]\n"
        f"dir = {folder}\nserial = $dir/serial\ncrypto_device = builtin\n"
        "signer_cert = $dir/tsa.crt\ncerts = $dir/tsa.crt\nsigner_key = $dir/tsa.key\nsigner_digest = sha256\n"
        "default_policy = 1.2.3.4.1\ndigests = sha256\naccuracy = secs:1\nordering = yes\ntsa_name = no\n"
        "ess_cert_id_chain = no\ness_cert_id_alg = sha256\n"
    )

    def transport(url, tsq):
        (folder / "q.tsq").write_bytes(tsq)
        run("ts", "-reply", "-config", "tsa.cnf", "-queryfile", "q.tsq", "-out", "r.tsr")
        return (folder / "r.tsr").read_bytes()

    return transport, folder / "ca.crt", folder / "tsa.crt"


def make_mbox(path) -> Path:
    box = mailbox.mbox(str(path))
    first = EmailMessage()
    first["From"] = "pat@example.test"
    first["To"] = "sam@example.test"
    first["Subject"] = "School form"
    first["Date"] = "Tue, 03 Mar 2026 10:00:00 -0600"
    first.set_content("The school form is due on March 9.")
    second = EmailMessage()
    second["From"] = "sam@example.test"
    second["To"] = "pat@example.test"
    second["Subject"] = "Re: School form"
    second["Date"] = "Tue, 03 Mar 2026 11:30:00 -0600"
    second.set_content("<html><body><p>Signed and <b>returned</b> the form.</p><script>x()</script></body></html>", subtype="html")
    box.add(first)
    box.add(second)
    box.flush()
    box.close()
    return Path(path)
