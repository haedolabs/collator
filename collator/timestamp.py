"""Outside timestamps (RFC 3161): a time-stamping authority signs a receipt's seal with the time.

Only the seal, a SHA-256 digest, is sent; nothing in it can be read back into the files. The request
is built and the reply read here, in the standard library. Checking the authority's signature needs
OpenSSL 1.1, 3, or 4 and the authority's CA certificate; without them the reply is kept, and the receipt
says how to check it.

Nothing is sent unless the person names an authority's address. Public authorities exist (FreeTSA
and DigiCert run them, for example); check an authority's terms before relying on it.
"""
from __future__ import annotations

import datetime as _dt
import re
import secrets
import shutil
import subprocess
import urllib.request
from pathlib import Path
from typing import Optional, Union

from . import VERSION, CollatorError, product_slug
from .fsutil import write_bytes_atomic

SHA256_OID = bytes.fromhex("0609608648016503040201")
SIGNED_DATA_OID = bytes.fromhex("06092a864886f70d010702")
TSTINFO_OID = bytes.fromhex("060b2a864886f70d0109100104")

_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_GEN_TIME_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?:\.(\d+))?Z$", re.ASCII)
_TST_OPT_ORDER = {0x30: 0, 0x01: 1, 0x02: 2, 0xA0: 3, 0xA1: 4}


class TimestampError(CollatorError):
    pass


def _length(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _tlv(tag: int, content: bytes) -> bytes:
    return bytes([tag]) + _length(len(content)) + content


def _der_int_bytes(value: int) -> bytes:
    if value < 0:
        raise ValueError("negative DER integer")
    if value == 0:
        return b"\x00"
    return value.to_bytes((value.bit_length() + 8) // 8, "big")


def build_request(digest_hex: str, nonce: Optional[Union[bytes, int]] = None) -> bytes:
    """A TimeStampReq for a SHA-256 digest, asking for the authority's certificate in the reply."""
    if not isinstance(digest_hex, str) or not _SHA256_HEX_RE.fullmatch(digest_hex):
        raise TimestampError("The seal digest must be 64 hexadecimal characters (SHA-256).")
    alg = _tlv(0x30, SHA256_OID + b"\x05\x00")
    imprint = _tlv(0x30, alg + _tlv(0x04, bytes.fromhex(digest_hex)))
    if nonce is None:
        nonce = secrets.token_bytes(8)
    nonce_val = int.from_bytes(nonce, "big") if isinstance(nonce, (bytes, bytearray)) else int(nonce)
    return _tlv(0x30, _tlv(0x02, b"\x01") + imprint + _tlv(0x02, _der_int_bytes(nonce_val)) + _tlv(0x01, b"\xff"))


def _read(data: bytes, i: int, limit: Optional[int] = None):
    end_limit = len(data) if limit is None else limit
    if i < 0 or i + 2 > end_limit:
        raise ValueError("truncated DER TLV")
    tag = data[i]
    if (tag & 0x1F) == 0x1F:
        raise ValueError("unsupported high-tag-number")
    n = data[i + 1]
    i += 2
    if n & 0x80:
        k = n & 0x7F
        if k == 0 or i + k > end_limit:
            raise ValueError("invalid DER length")
        n = int.from_bytes(data[i:i + k], "big")
        i += k
    if i + n > end_limit:
        raise ValueError("DER TLV overflows parent")
    return tag, i, i + n


def _children(data: bytes, start: int, end: int):
    i = start
    while i < end:
        tag, s, e = _read(data, i, end)
        yield tag, s, e
        i = e


def _der_int(data: bytes, start: int, end: int) -> int:
    if start >= end:
        raise ValueError("empty DER integer")
    return int.from_bytes(data[start:end], "big", signed=True)


def _iso(generalized: str) -> str:
    m = _GEN_TIME_RE.fullmatch(generalized)
    if not m:
        raise ValueError("malformed GeneralizedTime")
    y, mo, d, hh, mm, ss, frac = m.groups()
    _dt.date(int(y), int(mo), int(d))
    if not (0 <= int(hh) <= 23 and 0 <= int(mm) <= 59 and 0 <= int(ss) <= 60):
        raise ValueError("out-of-range GeneralizedTime")
    return f"{y}-{mo}-{d}T{hh}:{mm}:{ss}" + (f".{frac}" if frac else "") + "Z"


def parse_reply(tsr: bytes, digest_hex: str, nonce: Optional[Union[bytes, int]] = None) -> dict:
    """The reply's status, its time, its serial number, its nonce, and whether it names this SHA-256 digest."""
    expected_nonce = None
    if nonce is not None:
        expected_nonce = int.from_bytes(nonce, "big") if isinstance(nonce, (bytes, bytearray)) else int(nonce)
    out = {"status": None, "granted": False, "gen_time": None, "serial": None, "imprint_matches": False, "nonce": None}
    if expected_nonce is not None:
        out["nonce_matches"] = False
    try:
        top_tag, s, e = _read(tsr, 0, len(tsr))
        if top_tag != 0x30 or e != len(tsr):
            raise ValueError("not a DER TimeStampResp")
        kids = list(_children(tsr, s, e))
        if not (1 <= len(kids) <= 2) or kids[0][0] != 0x30:
            raise ValueError("missing PKIStatusInfo")
        status_info = list(_children(tsr, kids[0][1], kids[0][2]))
        if not status_info or status_info[0][0] != 0x02:
            raise ValueError("missing PKIStatus")
        out["status"] = _der_int(tsr, status_info[0][1], status_info[0][2])
        out["granted"] = out["status"] in (0, 1)
        if len(kids) < 2:
            return out
        # Traverse TimeStampToken (ContentInfo signedData -> SignedData -> encapContentInfo -> TSTInfo) strictly.
        tok_tag, tok_s, tok_e = kids[1]
        if tok_tag != 0x30:
            raise ValueError("TimeStampToken is not a SEQUENCE")
        ci = list(_children(tsr, tok_s, tok_e))
        if len(ci) != 2 or ci[0][0] != 0x06 or tsr[ci[0][1]:ci[0][2]] != SIGNED_DATA_OID[2:] or ci[1][0] != 0xA0:
            raise ValueError("ContentInfo is not SignedData")
        sd_wrap = list(_children(tsr, ci[1][1], ci[1][2]))
        if len(sd_wrap) != 1 or sd_wrap[0][0] != 0x30:
            raise ValueError("missing SignedData")
        sd = list(_children(tsr, sd_wrap[0][1], sd_wrap[0][2]))
        if len(sd) < 4 or sd[0][0] != 0x02 or sd[1][0] != 0x31 or sd[2][0] != 0x30:
            raise ValueError("malformed SignedData")
        eci = list(_children(tsr, sd[2][1], sd[2][2]))
        if len(eci) != 2 or eci[0][0] != 0x06 or tsr[eci[0][1]:eci[0][2]] != TSTINFO_OID[2:] or eci[1][0] != 0xA0:
            raise ValueError("encapContentInfo is not TSTInfo")
        oct_wrap = list(_children(tsr, eci[1][1], eci[1][2]))
        if len(oct_wrap) != 1 or oct_wrap[0][0] != 0x04:
            raise ValueError("missing TSTInfo OCTET STRING")
        tst_wrap = list(_children(tsr, oct_wrap[0][1], oct_wrap[0][2]))
        if len(tst_wrap) != 1 or tst_wrap[0][0] != 0x30:
            raise ValueError("missing TSTInfo SEQUENCE")
        fields = list(_children(tsr, tst_wrap[0][1], tst_wrap[0][2]))
        if (len(fields) < 5 or fields[0][0] != 0x02 or fields[1][0] != 0x06
                or fields[2][0] != 0x30 or fields[3][0] != 0x02 or fields[4][0] != 0x18):
            raise ValueError("malformed TSTInfo")
        imprint = list(_children(tsr, fields[2][1], fields[2][2]))
        if len(imprint) != 2 or imprint[0][0] != 0x30 or imprint[1][0] != 0x04:
            raise ValueError("malformed MessageImprint")
        alg = list(_children(tsr, imprint[0][1], imprint[0][2]))
        if not (1 <= len(alg) <= 2) or alg[0][0] != 0x06:
            raise ValueError("malformed hashAlgorithm")
        alg_params_ok = len(alg) == 1 or (alg[1][0] == 0x05 and alg[1][1] == alg[1][2])
        alg_is_sha256 = tsr[alg[0][1]:alg[0][2]] == SHA256_OID[2:] and alg_params_ok
        want_hex = digest_hex.lower() if isinstance(digest_hex, str) and _SHA256_HEX_RE.fullmatch(digest_hex) else ""
        hashed = tsr[imprint[1][1]:imprint[1][2]]
        imprint_matches = bool(alg_is_sha256 and want_hex and len(hashed) == 32 and hashed.hex() == want_hex)
        serial = _der_int(tsr, fields[3][1], fields[3][2])
        gen_time = _iso(tsr[fields[4][1]:fields[4][2]].decode("ascii"))
        last_ord = -1
        got_nonce = None
        for tag, fs, fe in fields[5:]:
            pos_ord = _TST_OPT_ORDER.get(tag)
            if pos_ord is None or pos_ord <= last_ord:
                raise ValueError("unexpected TSTInfo optional field")
            last_ord = pos_ord
            if tag == 0x02:
                got_nonce = _der_int(tsr, fs, fe)
        out["imprint_matches"] = imprint_matches
        out["serial"] = serial
        out["gen_time"] = gen_time
        out["nonce"] = got_nonce
        if expected_nonce is not None:
            out["nonce_matches"] = got_nonce is not None and got_nonce == expected_nonce
    except (IndexError, ValueError, UnicodeDecodeError):
        out["imprint_matches"] = False
        out["gen_time"] = None
        out["serial"] = None
        out["nonce"] = None
        if expected_nonce is not None:
            out["nonce_matches"] = False
        out["note"] = "the reply could not be read"
    return out


def http_post(url: str, tsq: bytes, timeout: int = 30) -> bytes:
    if not url.startswith(("https://", "http://")):
        raise TimestampError("The authority's address must start with https:// or http://.")
    req = urllib.request.Request(
        url, data=tsq, headers={"Content-Type": "application/timestamp-query", "User-Agent": f"{product_slug()}/{VERSION}"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as reply:
            return reply.read()
    except OSError as e:
        raise TimestampError(f"The authority could not be reached: {e}")


def stamp(digest_hex: str, url: str, folder: Path, transport=http_post) -> dict:
    """Asks the authority to date the digest. Keeps the request and the reply beside the receipt."""
    nonce = secrets.token_bytes(8)
    tsq = build_request(digest_hex, nonce=nonce)
    tsr = transport(url, tsq)
    info = parse_reply(tsr, digest_hex, nonce=nonce)
    if not info["granted"]:
        raise TimestampError(f"The authority refused the request (status {info['status']}).")
    if not info["imprint_matches"]:
        raise TimestampError("The authority's reply does not name this receipt's seal; it was not kept.")
    if not info.get("nonce_matches"):
        raise TimestampError("The authority's reply carries a different nonce; it was not kept.")
    if not info["gen_time"]:
        raise TimestampError("The authority's reply could not be read; it was not kept.")
    write_bytes_atomic(Path(folder) / "timestamp.tsq", tsq)
    write_bytes_atomic(Path(folder) / "timestamp.tsr", tsr)
    return {"url": url, "gen_time": info["gen_time"], "serial": info["serial"], "request": "timestamp.tsq", "reply": "timestamp.tsr"}


def supported_openssl(version: str) -> bool:
    """Whether `openssl version` names a release known to check a timestamp's signature."""
    return version.startswith(("OpenSSL 1.1", "OpenSSL 3", "OpenSSL 4"))


def openssl() -> Optional[str]:
    """The first supported OpenSSL in Homebrew's two places, then on the PATH."""
    for candidate in ("/opt/homebrew/bin/openssl", "/usr/local/bin/openssl", shutil.which("openssl")):
        if candidate and Path(candidate).exists():
            try:
                version = subprocess.run([candidate, "version"], capture_output=True, text=True, timeout=10).stdout
            except (OSError, subprocess.SubprocessError):
                continue
            if supported_openssl(version):
                return candidate
    return None


def verify_signature(tsr_path: Path, digest_hex: str, ca_file: Path, untrusted: Optional[Path] = None):
    """(True or False, what OpenSSL said), or (None, why it was not checked)."""
    exe = openssl()
    if exe is None:
        return None, "OpenSSL 1.1, 3, or 4 is not installed here, so the timestamp's signature was not checked"
    if not isinstance(digest_hex, str) or not _SHA256_HEX_RE.fullmatch(digest_hex):
        return False, "not a SHA-256 digest"
    try:
        info = parse_reply(Path(tsr_path).read_bytes(), digest_hex)
    except OSError as e:
        return False, f"could not read reply: {e}"
    if not info["granted"] or not info["imprint_matches"]:
        return False, info.get("note") or "the reply does not grant a SHA-256 timestamp for this seal"
    cmd = [exe, "ts", "-verify", "-digest", digest_hex.lower(), "-in", str(tsr_path), "-CAfile", str(ca_file)]
    if untrusted:
        cmd += ["-untrusted", str(untrusted)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    said = (r.stdout + r.stderr).strip().splitlines()
    ok = r.returncode == 0 and any("Verification: OK" in line for line in said)
    return ok, (said[-1] if said else "no output")
