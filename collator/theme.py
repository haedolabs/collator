"""Collator's look, in one place: the Haedo Labs™ design language as the Local Models Hub's dashboard and SimplyChord
draw it, for the page and for every HTML file Collator writes (the citation map, an issue, totals, the timeline, and a
trace).

- **Colors.** The shared neutrals on paper (light) or near-black (dark), as the computer is set, and one color,
  Haedo Labs™ Sapphire, only where it points to the product: the logo's point, the name's LATOR, links, the active tab, and
  the light line under the header. Words in the color take its text tint where the color itself reads under 4.5 to 1.
  No red and no green: a finding is told apart by its word and its mark first (held, look, does not hold), and color
  only adds weight.
- **Type.** Libre Franklin, 400 and 500 only, served by the page itself and carried inside every saved file, so nothing
  is fetched from another site (`collator/assets/`, with its license). Labels in small tracked capitals.
- **The header.** The logo, the name drawn in outlines (`brand/wordmark.svg`: HWT Unit Gothic, never set as text), and
  the maker credit in sapphire, over the light line.
- **Behind the page,** faint, numbered lines in the color, as on a court's pleading paper (`brand/lines.svg`):
  Collator finds a passage by its page and lines. Saved files leave them out, so they read and
  print clean.
- **The color setting,** on the page: Haedo Labs™ Sapphire by default, the Mac's system accent, or a color of one's
  own, kept per browser.
"""
from __future__ import annotations

import base64
import functools
import html
import re
import subprocess

from . import MAKER, ROOT

ASSETS = ROOT / "collator" / "assets"
BRAND = ROOT / "brand"
SAPPHIRE = "#0f52ba"
SAPPHIRE_TEXT_DARK = "#3879e4"

# The tokens, as the hub's dashboard names them. Panels keep the page's own ground, so the numbered lines show around
# them and never under words. Every text color reads 4.5 to 1 or more on its ground.
LIGHT = {"color-scheme": "light", "--plane": "#ece7df", "--ink": "#111110", "--ink-2": "#4a4641", "--muted": "#6b665f",
         "--grid": "rgba(17,17,16,.08)", "--ring": "rgba(17,17,16,.16)", "--edge": "rgba(17,17,16,.3)",
         "--hover": "rgba(17,17,16,.05)", "--track": "#dcd6cc", "--brand": SAPPHIRE, "--maker-text": SAPPHIRE, "--brand-text": SAPPHIRE,
         "--warning": "#73604f", "--critical": "#111110", "--motif": ".14"}
DARK = {"color-scheme": "dark", "--plane": "#111110", "--ink": "#ece7df", "--ink-2": "#b5afa5", "--muted": "#8d867c",
        "--grid": "rgba(236,231,223,.07)", "--ring": "#262522", "--edge": "#3a3834", "--hover": "rgba(236,231,223,.05)",
        "--track": "#242320", "--maker-text": SAPPHIRE_TEXT_DARK, "--brand-text": SAPPHIRE_TEXT_DARK,
        "--warning": "#bca496", "--critical": "#ece7df", "--motif": ".2"}


def _decl(d: dict) -> str:
    return " ".join(f"{k}: {v};" for k, v in d.items())


def tokens_css() -> str:
    return (f":root {{ {_decl(LIGHT)} }}\n"
            f"@media (prefers-color-scheme: dark) {{ :root:not([data-theme=\"light\"]) {{ {_decl(DARK)} }} }}\n"
            f":root[data-theme=\"dark\"] {{ {_decl(DARK)} }}\n")


@functools.lru_cache(maxsize=None)
def font_file(weight: int) -> bytes:
    return (ASSETS / f"libre-franklin-{weight}.woff2").read_bytes()


def fonts_css(served: bool) -> str:
    """The text face: from the page's own address, or carried in the file itself."""
    def src(w):
        if served:
            return f'url("/libre-franklin-{w}.woff2")'
        return 'url("data:font/woff2;base64,' + base64.b64encode(font_file(w)).decode() + '")'
    return "".join(f'@font-face {{ font-family: "Libre Franklin"; font-weight: {w}; font-style: normal; font-display: swap; '
                   f'src: {src(w)} format("woff2"); }}\n' for w in (400, 500))


BASE = """
* { box-sizing: border-box; }
html { background: var(--plane); }
body { margin: 0; color: var(--ink); background: transparent; -webkit-font-smoothing: antialiased; font-variant-numeric: tabular-nums;
  font: 400 14px/1.5 "Libre Franklin", -apple-system, BlinkMacSystemFont, "Helvetica Neue", "Segoe UI", sans-serif; }
b, strong, th { font-weight: 500; }   /* the face has two weights, 400 and 500: nothing is drawn heavier */
::selection { background: var(--brand); color: #ece7df; }
a { color: var(--ink); text-decoration: none; border-bottom: 1px solid var(--brand); }
a:hover { color: var(--brand-text); }
code, pre { font: 12.5px/1.45 ui-monospace, "SF Mono", Menlo, monospace; }
h1, h2, h3 { font-weight: 500; }
.lbl { font-size: 11px; font-weight: 500; letter-spacing: .22em; text-transform: uppercase; color: var(--muted); }
.muted { color: var(--muted); } .ink2 { color: var(--ink-2); }
/* the header: the logo, the drawn name, its maker; the light line under it */
.top { position: relative; display: flex; align-items: center; gap: 12px; padding: 16px 24px; flex-wrap: wrap; }
.top::after { content: ""; position: absolute; left: 0; right: 0; bottom: 0; height: 2px;
  background: linear-gradient(90deg, transparent 0%, var(--brand) 6%, var(--brand) 94%, transparent 100%); }
.brand { display: flex; align-items: center; gap: 12px; white-space: nowrap; margin-right: 12px; }
.brand .logo { width: 32px; height: 32px; display: block; flex: none; }
.brand .logo .pt { fill: var(--brand); }
.brand .mk { position: relative; display: block; line-height: 0; }
.brand .mk svg { display: block; height: 15px; width: auto; }
.brand .mk .a { fill: var(--ink); } .brand .mk .h { fill: var(--brand); }
.brand .tm { position: absolute; left: 100%; top: -2px; margin-left: 3px; font-size: 9px; line-height: 1; color: var(--muted); }
.brand .by { font-size: 11px; font-weight: 500; letter-spacing: .22em; text-transform: uppercase; color: var(--maker-text); background: var(--plane); border-bottom-color: transparent; margin-left: 10px; }
.brand .by:is(:hover, :focus-visible) { border-bottom-color: currentColor; }
.brand .tm2 { font-size: 8px; letter-spacing: 0; vertical-align: 5px; margin-left: 1px; }
.pill { padding: 4px 12px; border-radius: 999px; box-shadow: inset 0 0 0 1px var(--ring); font-size: 12.5px; color: var(--ink-2);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
/* controls, as SimplyChord's: outlined; the main action filled in the ink */
button, .btn { font: inherit; font-size: 13px; color: var(--ink); background: transparent; border: 1px solid var(--edge);
  border-radius: 8px; padding: 5px 12px; cursor: pointer; transition: border-color .15s, background .15s; }
button:hover, .btn:hover { border-color: var(--brand); }
button:active, .btn:active { background: var(--hover); }
.btn, .primary { background: var(--ink); color: var(--plane); border-color: var(--ink); font-weight: 500; }
.btn:hover, .primary:hover { border-color: var(--brand); box-shadow: 0 0 0 1px var(--brand); background: var(--ink); }
input[type=text], input[type=search], select, textarea { font: inherit; font-size: 14px; color: var(--ink); background: var(--plane);
  border: 1px solid var(--edge); border-radius: 8px; padding: 6px 10px; }
input::placeholder, textarea::placeholder { color: var(--muted); }
input:focus, select:focus, textarea:focus { outline: none; border-color: var(--brand); }
:focus-visible { outline: 2px solid var(--brand); outline-offset: 1px; }
input:focus-visible, select:focus-visible, textarea:focus-visible { outline: none; }
/* tabs: small tracked capitals, the open one underlined in the color */
.tabs { display: flex; flex-wrap: wrap; gap: 8px 20px; }
.tabs button { border: 0; border-bottom: 2px solid transparent; border-radius: 0; padding: 2px 0 4px; margin-right: -.22em;
  font-size: 11px; font-weight: 500; letter-spacing: .22em; text-transform: uppercase; color: var(--muted); background: none; }
.tabs button:hover { color: var(--ink); border-bottom-color: var(--ring); box-shadow: none; }
.tabs button.on { color: var(--ink); border-bottom-color: var(--brand); }
.panel { background: var(--plane); border: 1px solid var(--ring); border-radius: 12px; padding: 18px 20px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th { text-align: left; font-size: 11px; color: var(--ink-2); padding: 6px 8px; border-bottom: 1px solid var(--ring); white-space: nowrap; }
td { padding: 6px 8px; border-bottom: 1px solid var(--grid); vertical-align: top; }
td.num, th.num, td.n, th.n { text-align: right; }
.badge { display: inline-flex; align-items: center; gap: 4px; font-size: 10px; font-weight: 500; letter-spacing: .16em;
  text-transform: uppercase; padding: 1px 8px; border-radius: 999px; box-shadow: inset 0 0 0 1px var(--ring); color: var(--ink-2); white-space: nowrap; }
/* findings: the word and the mark first; color only adds weight. No red, no green. */
.ok { color: var(--brand-text); } .check { color: var(--warning); font-weight: 500; } .stop { color: var(--critical); font-weight: 500; }
blockquote { margin: 6px 0; padding: 2px 0 2px 12px; border-left: 2px solid var(--brand); color: var(--ink-2); }
pre { white-space: pre-wrap; background: transparent; box-shadow: inset 0 0 0 1px var(--ring); padding: 10px 12px; border-radius: 8px; }
footer, .foot { color: var(--muted); font-size: 12px; }
@media (prefers-reduced-motion: reduce) { * { transition: none !important; } }
"""

# A saved file: a document to read, send, or print. No numbered lines behind it; white paper when printed.
DOC = """
main { max-width: 1000px; margin: 0 auto; padding: 28px 24px 72px; }
h1 { font-size: 22px; line-height: 1.3; margin: 0 0 4px; }
@media (max-width: 640px) { .top { padding: 14px 16px; } .brand .by { display: none; } main { padding: 20px 16px 56px; } }
@media print { html { background: #fff; } :root { --plane: #fff; } a { border-bottom: 0; } .top { padding: 0 0 12px; } main { padding: 18px 0 0; } }
"""


@functools.lru_cache(maxsize=None)
def _svg(name: str) -> str:
    return (BRAND / name).read_text(encoding="utf-8").strip()


def logo_svg(size: int = 32) -> str:
    """The logo, in the page itself, so its point follows the color setting."""
    t = re.sub(r' width="\d+" height="\d+"', f' width="{size}" height="{size}" class="logo" aria-hidden="true"', _svg("logo.svg"), count=1)
    return t.replace(f'fill="{SAPPHIRE}"', f'fill="{SAPPHIRE}" class="pt"', 1)


def wordmark_svg() -> str:
    """The name drawn in outlines; its height is set by the page."""
    return re.sub(r' width="\d+" height="\d+"', "", _svg("wordmark.svg"), count=1)


def brand_html(by: bool = True) -> str:
    maker = re.sub(r'([™®])$', r'<span class="tm2">\1</span>', html.escape(MAKER))
    credit = f'<a class="by" href="https://haedolabs.com/" target="_blank" rel="noopener noreferrer">By {maker}.</a>' if by else ""
    return ('<div class="brand">' + logo_svg() + '<span class="mk">' + wordmark_svg() + '<span class="tm">™</span></span>'
            + credit + "</div>")


def open_doc(title: str, css: str = "", label: str = "") -> str:
    """The start of a saved file, up to its <main>: the face carried inside, the tokens, the header."""
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{html.escape(title)}</title><style>{fonts_css(False)}{tokens_css()}{BASE}{DOC}{css}</style></head><body>"
            f'<header class="top">{brand_html()}' + (f'<span class="lbl">{html.escape(label)}</span>' if label else "")
            + "</header><main>")


def close_doc() -> str:
    return "</main></body></html>"


# The page's own: the numbered lines behind it, the header's color setting, and the narrow screen.
PAGE_CSS = """
body::before { content: ""; position: fixed; inset: 0; z-index: -1; pointer-events: none; opacity: var(--motif); background: var(--brand);
  -webkit-mask: url("/lines.svg") 0 0 / 640px repeat; mask: url("/lines.svg") 0 0 / 640px repeat; }
.top .grow { flex: 1; }
#accent { font: inherit; font-size: 13px; color: var(--ink); background: transparent; border: 1px solid var(--edge); border-radius: 8px; padding: 5px 8px; cursor: pointer; }
#accent:hover, #accent:focus-visible { border-color: var(--brand); outline: none; }
#accent option { background: var(--plane); color: var(--ink); }
#accent-own { width: 28px; height: 28px; padding: 0; border: 1px solid var(--edge); border-radius: 8px; background: none; cursor: pointer; }
#accent-own::-webkit-color-swatch-wrapper { padding: 3px; } #accent-own::-webkit-color-swatch { border: 0; border-radius: 5px; }
@media (max-width: 760px) { .top { padding: 14px 16px; gap: 10px; } .brand .by, .top .grow { display: none; } }
"""

# The color setting: Haedo Labs™ Sapphire by default, the Mac's system accent (/api/accent), or a color of one's own,
# kept per browser. A color other than Sapphire gets its text tint solved here: moved toward the ink's opposite until
# it reads 4.5 to 1 on the page's ground (Sapphire's tint is the house's own, in the tokens).
ACCENT_JS = r"""
const SAPPHIRE = "#0f52ba";
let ACCENT = {mode: "sapphire", own: SAPPHIRE}, SYSTEM = null;
function lin(c) { c /= 255; return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); }
function lum(hex) { const n = parseInt(hex.slice(1), 16); return 0.2126 * lin(n >> 16 & 255) + 0.7152 * lin(n >> 8 & 255) + 0.0722 * lin(n & 255); }
function ratio(a, b) { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); }
function mix(a, b, t) { const p = parseInt(a.slice(1), 16), q = parseInt(b.slice(1), 16);
  return "#" + [16, 8, 0].map(s => Math.round((p >> s & 255) * (1 - t) + (q >> s & 255) * t).toString(16).padStart(2, "0")).join(""); }
function textTint(color, ground) {
  if (ratio(color, ground) >= 4.5) return color;
  const toward = lum(ground) < 0.2 ? "#ffffff" : "#000000";
  for (let t = 0.05; t < 1; t += 0.05) { const c = mix(color, toward, t); if (ratio(c, ground) >= 4.5) return c; }
  return toward;
}
function ground() { const p = getComputedStyle(document.documentElement).getPropertyValue("--plane").trim(); return /^#[0-9a-f]{6}$/i.test(p) ? p : "#ece7df"; }
function applyAccent() {
  const root = document.documentElement.style;
  const color = ACCENT.mode === "own" ? ACCENT.own : ACCENT.mode === "system" && SYSTEM ? SYSTEM.color : null;
  root.removeProperty("--brand"); root.removeProperty("--brand-text");
  if (color) { root.setProperty("--brand", color); root.setProperty("--brand-text", textTint(color, ground())); }
  $("accent").value = ACCENT.mode; $("accent-own").hidden = ACCENT.mode !== "own"; $("accent-own").value = ACCENT.own;
  $("accent").options[1].textContent = "System accent" + (SYSTEM ? " (" + SYSTEM.name + ")" : "");
}
async function readSystemAccent() {
  try { const r = await fetch("/api/accent"); if (r.ok) { const j = await r.json(); if (/^#[0-9a-f]{6}$/i.test(j.color || "")) SYSTEM = j; } } catch (e) { /* Sapphire stays */ }
  applyAccent();
}
function saveAccent() { try { localStorage.setItem("accent", JSON.stringify(ACCENT)); } catch (e) {} }
$("accent").addEventListener("change", ev => { ACCENT.mode = ev.target.value; saveAccent(); applyAccent(); if (ACCENT.mode === "own") $("accent-own").click(); });
$("accent-own").addEventListener("input", ev => { ACCENT.own = ev.target.value; saveAccent(); applyAccent(); });
document.addEventListener("visibilitychange", () => { if (!document.hidden && ACCENT.mode === "system") readSystemAccent(); });
try { matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyAccent); } catch (e) {}
try { const a = JSON.parse(localStorage.getItem("accent") || "null");
  if (a && ["sapphire", "system", "own"].includes(a.mode)) ACCENT = {mode: a.mode, own: /^#[0-9a-f]{6}$/i.test(a.own || "") ? a.own : SAPPHIRE}; } catch (e) {}
applyAccent(); readSystemAccent();
"""

ACCENT_CONTROLS = (f'<select id="accent" title="The page\'s color: {MAKER} Sapphire, the Mac\'s system accent (System Settings, '
                   f'Appearance), or a color of your own" aria-label="Color"><option value="sapphire">{MAKER} Sapphire</option>'
                   '<option value="system">System accent</option><option value="own">Your own color</option></select>'
                   '<input type="color" id="accent-own" value="#0f52ba" title="Your own color" aria-label="Your own color" hidden>')

# The Mac's accent color (System Settings, Appearance: AppleAccentColor), with the sRGB value macOS draws for it. No key
# is Multicolor, which draws blue. As SimplyChord reads it.
ACCENTS = {-1: ("Graphite", "#989898"), 0: ("Red", "#e0383e"), 1: ("Orange", "#f7821b"), 2: ("Yellow", "#ffc726"),
           3: ("Green", "#62ba46"), 4: ("Blue", "#007aff"), 5: ("Purple", "#953d96"), 6: ("Pink", "#f74f9e")}


def accent() -> dict:
    """-> {name, color}: the Mac's accent now, read on each call."""
    try:
        r = subprocess.run(["defaults", "read", "-g", "AppleAccentColor"], capture_output=True, text=True, timeout=3)
        n = int(r.stdout.strip()) if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        n = None
    name, color = ACCENTS.get(n, ("Multicolor", ACCENTS[4][1]))
    return {"name": name, "color": color}


# Served by the page without its key, the same for everyone, on this computer only.
STATIC = {"/favicon.svg": (BRAND / "logo.svg", "image/svg+xml"), "/favicon.png": (BRAND / "logo-32.png", "image/png"),
          "/favicon.ico": (BRAND / "logo-32.png", "image/png"), "/lines.svg": (BRAND / "lines.svg", "image/svg+xml"),
          "/libre-franklin-400.woff2": (ASSETS / "libre-franklin-400.woff2", "font/woff2"),
          "/libre-franklin-500.woff2": (ASSETS / "libre-franklin-500.woff2", "font/woff2")}
