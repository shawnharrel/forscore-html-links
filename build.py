#!/usr/bin/env python3
"""
Convert plain-text gig set lists (input/*.txt) into tappable HTML pages
(docs/gigs/*.html) that link into forScore via the forscore://open URL
scheme, plus a docs/index.html listing every gig.

Run it with:
    python3 build.py

See README.md for the input file format.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent
INPUT_DIR = ROOT / "input"
DOCS_DIR = ROOT / "docs"
GIGS_DIR = DOCS_DIR / "gigs"

HEADER_LABELS = {"#", "title", "page", "vocal", "chart notes", "chart note", "notes"}
SET_RE = re.compile(r"^\s*set\s+(\d+)\b\s*:?\s*$", re.IGNORECASE)
META_RE = re.compile(r"^\s*(title|book|offset|date)\s*:\s*(.*)$", re.IGNORECASE)
OVERRIDE_RE = re.compile(r"\{\s*(book|offset)\s*:\s*([^}]+?)\s*\}", re.IGNORECASE)
INT_TOKEN_RE = re.compile(r"^\d+\.?$")
PAGE_RE = re.compile(r"^\d+$")
NO_PAGE_TOKENS = {"-", "\u2013", "\u2014", "n/a", "na", "tbd"}  # -, en dash, em dash


@dataclass
class Tune:
    number: str
    title: str
    page: int | None
    vocal: bool
    notes: str
    book: str
    offset: int
    no_link_reason: str = ""

    @property
    def has_link(self) -> bool:
        return self.page is not None

    @property
    def forscore_url(self) -> str:
        final_page = self.page + self.offset
        return f"forscore://open?score={quote(self.book, safe='')}&page={final_page}"


@dataclass
class SetList:
    label: str
    tunes: list[Tune] = field(default_factory=list)


@dataclass
class Gig:
    slug: str
    title: str
    book: str
    offset: int
    gig_date: date | None
    sets: list[SetList] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "gig"


def is_header_label(token: str) -> bool:
    return token.strip().lower() in HEADER_LABELS


def parse_page(token: str) -> int | None:
    token = token.strip()
    if PAGE_RE.match(token):
        return int(token)
    return None


def extract_overrides(notes: str, default_book: str, default_offset: int) -> tuple[str, str, int]:
    """Pull {book: ...} / {offset: ...} directives out of a notes string."""
    book, offset = default_book, default_offset
    for match in OVERRIDE_RE.finditer(notes):
        key, value = match.group(1).lower(), match.group(2).strip()
        if key == "book":
            book = value
        elif key == "offset":
            try:
                offset = int(value)
            except ValueError:
                pass
    clean_notes = OVERRIDE_RE.sub("", notes).strip()
    clean_notes = re.sub(r"\s{2,}", " ", clean_notes)
    return clean_notes, book, offset


def parse_tune_block(tokens: list[str], set_label: str, book: str, offset: int,
                      warnings: list[str]) -> list[Tune]:
    tunes: list[Tune] = []
    i = 0
    n = len(tokens)
    while i < n:
        num_tok = tokens[i]
        if not INT_TOKEN_RE.match(num_tok):
            warnings.append(
                f"{set_label}: unexpected text '{num_tok}' where a tune number "
                "was expected; skipped."
            )
            i += 1
            continue
        number = num_tok.rstrip(".")
        i += 1

        if i >= n:
            warnings.append(f"{set_label}: tune #{number} has no title; skipped.")
            break
        title = tokens[i]
        i += 1

        page_token = None
        if i < n and (PAGE_RE.match(tokens[i]) or tokens[i].strip().lower() in NO_PAGE_TOKENS
                      or tokens[i].strip() in ("\u2014", "\u2013", "-")):
            page_token = tokens[i]
            i += 1

        vocal = False
        if i < n and "\U0001F3A4" in tokens[i] and not INT_TOKEN_RE.match(tokens[i]):
            vocal = True
            i += 1

        notes_parts = []
        while i < n and not INT_TOKEN_RE.match(tokens[i]):
            notes_parts.append(tokens[i])
            i += 1
        raw_notes = " ".join(p for p in notes_parts if p).strip()

        clean_notes, tune_book, tune_offset = extract_overrides(raw_notes, book, offset)

        page = parse_page(page_token) if page_token else None
        no_link_reason = ""
        if page is None:
            if re.search(r"not in book", clean_notes, re.IGNORECASE):
                no_link_reason = "not in book"
            elif page_token is None:
                no_link_reason = "no page given"
            else:
                no_link_reason = f"unrecognized page '{page_token}'"

        if page is not None and page < 1:
            warnings.append(f"{set_label}: tune #{number} '{title}' has an invalid page ({page_token}).")

        tunes.append(Tune(
            number=number,
            title=title,
            page=page,
            vocal=vocal,
            notes=clean_notes,
            book=tune_book,
            offset=tune_offset,
            no_link_reason=no_link_reason,
        ))
    return tunes


def split_set_blocks(lines: list[str]) -> list[tuple[str, list[str]]]:
    """Split body lines into (set label, lines) blocks using 'Set N' headers."""
    blocks: list[tuple[str, list[str]]] = []
    current_label = None
    current_lines: list[str] = []
    for line in lines:
        m = SET_RE.match(line)
        if m:
            if current_label is not None:
                blocks.append((current_label, current_lines))
            current_label = f"Set {m.group(1)}"
            current_lines = []
        else:
            if current_label is None:
                continue  # stray text before first "Set N" header; ignore
            current_lines.append(line)
    if current_label is not None:
        blocks.append((current_label, current_lines))
    return blocks


def parse_set_lines(raw_lines: list[str], set_label: str, book: str, offset: int,
                     warnings: list[str]) -> SetList:
    non_blank = [ln.strip() for ln in raw_lines if ln.strip()]
    non_blank = [ln for ln in non_blank if not is_header_label(ln)]

    tab_lines = [ln for ln in raw_lines if "\t" in ln]
    if tab_lines:
        tunes: list[Tune] = []
        for line in raw_lines:
            if not line.strip():
                continue
            cells = [c.strip() for c in line.split("\t")]
            if cells and is_header_label(cells[0]):
                continue
            cells += [""] * (5 - len(cells))
            num_tok, title, page_token, vocal_token, notes_raw = cells[:5]
            if not INT_TOKEN_RE.match(num_tok.strip()):
                warnings.append(f"{set_label}: skipped row with no tune number: {line!r}")
                continue
            number = num_tok.strip().rstrip(".")
            vocal = "\U0001F3A4" in vocal_token
            clean_notes, tune_book, tune_offset = extract_overrides(notes_raw.strip(), book, offset)
            page = parse_page(page_token)
            no_link_reason = ""
            if page is None:
                if re.search(r"not in book", clean_notes, re.IGNORECASE):
                    no_link_reason = "not in book"
                elif not page_token.strip():
                    no_link_reason = "no page given"
                else:
                    no_link_reason = f"unrecognized page '{page_token}'"
            tunes.append(Tune(
                number=number, title=title.strip(), page=page, vocal=vocal,
                notes=clean_notes, book=tune_book, offset=tune_offset,
                no_link_reason=no_link_reason,
            ))
        return SetList(label=set_label, tunes=tunes)

    tunes = parse_tune_block(non_blank, set_label, book, offset, warnings)
    return SetList(label=set_label, tunes=tunes)


def parse_gig_file(path: Path) -> Gig:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()

    meta: dict[str, str] = {}
    body_start = 0
    for idx, line in enumerate(lines):
        if SET_RE.match(line):
            body_start = idx
            break
        m = META_RE.match(line)
        if m:
            meta[m.group(1).lower()] = m.group(2).strip()
        body_start = idx + 1

    title = meta.get("title") or path.stem.replace("-", " ").replace("_", " ").title()
    book = meta.get("book", "")
    warnings: list[str] = []
    if not book:
        warnings.append("No 'Book:' declared at the top of the file; links will have an empty score title.")
    try:
        offset = int(meta.get("offset", "0"))
    except ValueError:
        warnings.append(f"Offset '{meta.get('offset')}' is not a number; using 0.")
        offset = 0

    gig_date: date | None = None
    if meta.get("date"):
        try:
            gig_date = datetime.strptime(meta["date"].strip(), "%Y-%m-%d").date()
        except ValueError:
            warnings.append(f"Date '{meta['date']}' is not in YYYY-MM-DD format; ignored.")
    if gig_date is None:
        m = re.match(r"^(\d{4}-\d{2}-\d{2})", path.stem)
        if m:
            gig_date = datetime.strptime(m.group(1), "%Y-%m-%d").date()
        else:
            gig_date = datetime.fromtimestamp(path.stat().st_mtime).date()
            warnings.append(
                f"No 'Date:' field and no YYYY-MM-DD prefix in filename; "
                f"using file's modified date ({gig_date})."
            )

    slug = slugify(path.stem)
    gig = Gig(slug=slug, title=title, book=book, offset=offset, gig_date=gig_date)

    blocks = split_set_blocks(lines[body_start:])
    if not blocks:
        warnings.append("No 'Set N' sections found; nothing to parse.")
    for label, block_lines in blocks:
        gig.sets.append(parse_set_lines(block_lines, label, book, offset, warnings))

    gig.warnings = warnings
    return gig


# --------------------------------------------------------------------------
# HTML rendering
# --------------------------------------------------------------------------

GIG_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{title}</title>
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="{short_title}">
<meta name="mobile-web-app-capable" content="yes">
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; -webkit-tap-highlight-color: transparent; }}
  html, body {{ margin: 0; padding: 0; background: #121212; color: #eee;
    font-family: -apple-system, BlinkMacSystemFont, "Helvetica Neue", Arial, sans-serif; }}
  a {{ color: inherit; text-decoration: none; }}
  header.top {{
    position: sticky; top: 0; z-index: 10; background: #1a1a1a;
    border-bottom: 1px solid #333; padding: env(safe-area-inset-top) 12px 0 12px;
  }}
  header.top h1 {{
    font-size: 1.05rem; font-weight: 600; margin: 10px 4px 10px 4px; color: #fff;
  }}
  header.top .sub {{ font-size: 0.78rem; color: #999; margin: -8px 4px 10px 4px; }}
  nav.tabs {{ display: flex; gap: 8px; padding-bottom: 10px; }}
  nav.tabs button {{
    flex: 1; font-size: 1.05rem; font-weight: 600; padding: 14px 8px;
    border: none; border-radius: 10px; background: #2a2a2a; color: #bbb;
  }}
  nav.tabs button.active {{ background: #ffcc66; color: #1a1a1a; }}
  main {{ padding: 8px 0 60px 0; }}
  section.set {{ display: none; }}
  section.set.active {{ display: block; }}
  .tune {{
    display: flex; align-items: center; gap: 12px;
    padding: 16px 16px; border-bottom: 1px solid #262626;
  }}
  .tune.linked {{ cursor: pointer; }}
  .tune.linked:active {{ background: #1f1f1f; }}
  .tune.nolink {{ opacity: 0.45; }}
  .tune .num {{
    flex: 0 0 2.1rem; font-size: 1.1rem; font-weight: 700; color: #777; text-align: right;
  }}
  .tune .body {{ flex: 1 1 auto; min-width: 0; }}
  .tune .title-row {{ display: flex; align-items: baseline; gap: 6px; flex-wrap: wrap; }}
  .tune .title {{ font-size: 1.15rem; font-weight: 600; color: #fff; }}
  .tune .mic {{ font-size: 1rem; }}
  .tune .notes {{
    margin-top: 4px; display: inline-block; font-size: 0.85rem; font-weight: 600;
    color: #1a1a1a; background: #ffcc66; padding: 2px 8px; border-radius: 6px;
  }}
  .tune .no-link-reason {{ margin-top: 4px; font-size: 0.82rem; color: #777; font-style: italic; }}
  .tune .page {{
    flex: 0 0 auto; font-size: 1.1rem; font-weight: 700; color: #ffcc66;
    min-width: 2.6rem; text-align: right;
  }}
  .tune.nolink .page {{ color: #666; }}
  footer {{ text-align: center; color: #555; font-size: 0.75rem; padding: 24px 12px 40px; }}
  footer a {{ color: #888; text-decoration: underline; }}
</style>
</head>
<body>
<header class="top">
  <h1>{title}</h1>
  <div class="sub">{book_sub}</div>
  <nav class="tabs" id="tabs">
{tab_buttons}
  </nav>
</header>
<main id="main">
{set_sections}
</main>
<footer><a href="../index.html">&larr; all gigs</a></footer>
<script>
(function() {{
  var key = "forscore-tab:{slug}";
  var tabs = document.querySelectorAll("#tabs button");
  var sections = document.querySelectorAll("section.set");
  function activate(i) {{
    tabs.forEach(function(b, idx) {{ b.classList.toggle("active", idx === i); }});
    sections.forEach(function(s, idx) {{ s.classList.toggle("active", idx === i); }});
    try {{ localStorage.setItem(key, i); }} catch (e) {{}}
  }}
  tabs.forEach(function(b, idx) {{
    b.addEventListener("click", function() {{ activate(idx); }});
  }});
  var saved = 0;
  try {{
    var v = parseInt(localStorage.getItem(key), 10);
    if (!isNaN(v) && v >= 0 && v < tabs.length) saved = v;
  }} catch (e) {{}}
  activate(saved);
}})();
</script>
</body>
</html>
"""

TUNE_LINKED_TEMPLATE = """    <a class="tune linked" href="{url}">
      <div class="num">{number}</div>
      <div class="body">
        <div class="title-row">
          <span class="title">{title}</span>{mic}
        </div>
        {notes_html}
      </div>
      <div class="page">{page}</div>
    </a>
"""

TUNE_NOLINK_TEMPLATE = """    <div class="tune nolink">
      <div class="num">{number}</div>
      <div class="body">
        <div class="title-row">
          <span class="title">{title}</span>{mic}
        </div>
        {notes_html}
        <div class="no-link-reason">{reason}</div>
      </div>
      <div class="page">{page}</div>
    </div>
"""


def render_tune(tune: Tune) -> str:
    title = html.escape(tune.title)
    mic = ' <span class="mic">\U0001F3A4</span>' if tune.vocal else ""
    notes_html = f'<div class="notes">{html.escape(tune.notes)}</div>' if tune.notes else ""
    if tune.has_link:
        return TUNE_LINKED_TEMPLATE.format(
            url=html.escape(tune.forscore_url, quote=True),
            number=html.escape(tune.number),
            title=title,
            mic=mic,
            notes_html=notes_html,
            page=tune.page,
        )
    return TUNE_NOLINK_TEMPLATE.format(
        number=html.escape(tune.number),
        title=title,
        mic=mic,
        notes_html=notes_html,
        reason=html.escape(tune.no_link_reason or "no page"),
        page="&mdash;",
    )


def render_gig_html(gig: Gig) -> str:
    tab_buttons = "\n".join(
        f'    <button type="button">{html.escape(s.label)}</button>' for s in gig.sets
    )
    set_sections = []
    for s in gig.sets:
        tunes_html = "".join(render_tune(t) for t in s.tunes)
        set_sections.append(f'  <section class="set">\n{tunes_html}  </section>')
    book_sub = html.escape(gig.book) if gig.book else ""
    if gig.offset:
        book_sub += f" (offset {gig.offset:+d})"
    return GIG_TEMPLATE.format(
        title=html.escape(gig.title),
        short_title=html.escape(gig.title[:30]),
        book_sub=book_sub,
        tab_buttons=tab_buttons,
        set_sections="\n".join(set_sections),
        slug=gig.slug,
    )


INDEX_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Set Lists</title>
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="Set Lists">
<meta name="mobile-web-app-capable" content="yes">
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; -webkit-tap-highlight-color: transparent; }}
  html, body {{ margin: 0; padding: 0; background: #121212; color: #eee;
    font-family: -apple-system, BlinkMacSystemFont, "Helvetica Neue", Arial, sans-serif; }}
  a {{ color: inherit; text-decoration: none; }}
  h1 {{ padding: env(safe-area-inset-top) 16px 0 16px; font-size: 1.3rem; }}
  ul {{ list-style: none; margin: 0; padding: 0 0 40px 0; }}
  li a {{
    display: block; padding: 18px 16px; border-bottom: 1px solid #262626;
  }}
  li a:active {{ background: #1f1f1f; }}
  .gig-title {{ font-size: 1.15rem; font-weight: 600; color: #fff; }}
  .gig-meta {{ margin-top: 4px; font-size: 0.85rem; color: #999; }}
</style>
</head>
<body>
<h1>Set Lists</h1>
<ul>
{items}
</ul>
</body>
</html>
"""


def render_index_html(gigs: list[Gig]) -> str:
    ordered = sorted(gigs, key=lambda g: g.gig_date or date.min, reverse=True)
    items = []
    for g in ordered:
        date_str = g.gig_date.isoformat() if g.gig_date else ""
        meta = " &middot; ".join(x for x in (date_str, html.escape(g.book)) if x)
        items.append(
            f'  <li><a href="gigs/{g.slug}.html">'
            f'<div class="gig-title">{html.escape(g.title)}</div>'
            f'<div class="gig-meta">{meta}</div></a></li>'
        )
    return INDEX_TEMPLATE.format(items="\n".join(items))


def main() -> None:
    INPUT_DIR.mkdir(exist_ok=True)
    GIGS_DIR.mkdir(parents=True, exist_ok=True)

    input_files = sorted(INPUT_DIR.glob("*.txt"))
    if not input_files:
        print(f"No .txt files found in {INPUT_DIR}/")
        return

    gigs: list[Gig] = []
    for path in input_files:
        gig = parse_gig_file(path)
        gigs.append(gig)
        out_path = GIGS_DIR / f"{gig.slug}.html"
        out_path.write_text(render_gig_html(gig), encoding="utf-8")

        print(f"\n=== {path.name} -> docs/gigs/{gig.slug}.html ===")
        print(f"  Title : {gig.title}")
        print(f"  Book  : {gig.book or '(none)'}   Offset: {gig.offset:+d}")
        print(f"  Date  : {gig.gig_date}")
        for s in gig.sets:
            linked = sum(1 for t in s.tunes if t.has_link)
            print(f"  {s.label}: {len(s.tunes)} tunes ({linked} linked, {len(s.tunes) - linked} grayed out)")
        if gig.warnings:
            print("  Warnings:")
            for w in gig.warnings:
                print(f"    - {w}")

    index_path = DOCS_DIR / "index.html"
    index_path.write_text(render_index_html(gigs), encoding="utf-8")
    print(f"\nWrote {index_path.relative_to(ROOT)} listing {len(gigs)} gig(s).")


if __name__ == "__main__":
    main()
