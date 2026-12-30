"""Render docs/WHITEPAPER.md into a styled, book-like PDF
(docs/Syrudas-AI-Whitepaper.pdf).

Layout: a title page, a contents page, then each ## section/chapter starts at
the top of a fresh page with a rule beneath the heading. Running headers show
the paper title on the left and the current chapter on the right (omitted on a
chapter's opening page); page numbers sit centred in the footer.

Short chapters may end partway down their last page (normal book behaviour).
To avoid a chapter ending with a one-line runt page, the renderer estimates
each section's page count and slightly tightens the leading of a section whose
last page would be nearly empty, if that pulls the content back one page.

Purpose-built for this document's markdown subset: title, ## sections,
paragraphs, fenced code blocks, pipe tables, bullet/numbered lists, inline
bold/italic/code. Rerun after editing the whitepaper.
"""
from __future__ import annotations

import math
import re
import sys
import tempfile
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    HRFlowable, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer,
    Table, TableStyle, XPreformatted,
)
from reportlab.platypus.tableofcontents import TableOfContents

MARGIN = 1.0 * inch
BODY_SIZE = 11.0
TOP_MARGIN = 0.65 * inch
BOTTOM_MARGIN = 0.82 * inch
# reportlab's default Frame adds 6pt padding on every side.
FRAME_PADDING = 12.0
# A section whose last page would be less full than this gets tightened to
# try to fit on one fewer page (never below RUNT_MIN_SCALE).
RUNT_FILL = 0.22
RUNT_SCALES = (0.97, 0.94, 0.91, 0.88, 0.85)
RUNT_MIN_SCALE = 0.85

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "WHITEPAPER.md"
OUT = ROOT / "docs" / "Syrudas-AI-Whitepaper.pdf"

# the cover version is substituted at render time rather than hand-typed: a
# stale number on a shipped PDF is exactly the kind of drift the document
# claims not to have
sys.path.insert(0, str(ROOT))
from server.config import APP_VERSION  # noqa: E402

INK = colors.HexColor("#1c2333")
ACCENT = colors.HexColor("#3b5fc0")
DIM = colors.HexColor("#5a6172")
CODE_BG = colors.HexColor("#f2f4f8")
BORDER = colors.HexColor("#c9cfdb")

BASE = dict(fontName="Helvetica", fontSize=BODY_SIZE, leading=15.0,
            textColor=INK)
STYLES = {
    "title": ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=26,
                            leading=32, textColor=INK, alignment=TA_CENTER),
    "meta": ParagraphStyle("meta", fontName="Helvetica", fontSize=11,
                           leading=15, textColor=DIM, alignment=TA_CENTER),
    # Each ## heading opens a fresh page, so it needs no space before it.
    "h1": ParagraphStyle("h1", fontName="Helvetica-Bold", fontSize=18,
                         leading=22, textColor=ACCENT, spaceBefore=0,
                         spaceAfter=0),
    # Ragged right rather than justified: without hyphenation, justifying this
    # measure opens rivers of white space and irregular word gaps, which costs
    # more legibility than the tidy right edge buys.
    # Widows/orphans are allowed so pages fill to the bottom.
    "body": ParagraphStyle("body", spaceAfter=6,
                           allowWidows=1, allowOrphans=1, **BASE),
    "bullet": ParagraphStyle("bullet", leftIndent=16, bulletIndent=4,
                             spaceAfter=3.5, allowWidows=1, allowOrphans=1, **BASE),
    "code": ParagraphStyle("code", fontName="Courier", fontSize=7.4, leading=8.8,
                           textColor=INK, backColor=CODE_BG, borderColor=BORDER,
                           borderWidth=0.6, borderPadding=5, spaceBefore=3, spaceAfter=6),
    "cell": ParagraphStyle("cell", fontName="Helvetica", fontSize=9,
                           leading=11.2, textColor=INK),
    "cellhead": ParagraphStyle("cellhead", fontName="Helvetica-Bold", fontSize=9,
                               leading=11.2, textColor=colors.white),
    "toc": ParagraphStyle("toc", fontName="Helvetica", fontSize=11,
                          leading=16.5, textColor=INK),
}


# standard Type1 fonts are WinAnsi-only: map box-drawing art to ASCII
BOX_TO_ASCII = str.maketrans({
    "┌": "+", "┐": "+", "└": "+", "┘": "+", "├": "+", "┤": "+",
    "┬": "+", "┴": "+", "┼": "+", "─": "-", "│": "|",
    "►": ">", "◄": "<", "▲": "^", "▼": "v",
})


def esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def inline(text: str) -> str:
    """Markdown inline formatting -> reportlab XML markup."""
    text = esc(text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<i>\1</i>", text)
    text = re.sub(r"`([^`]+)`", r'<font face="Courier" size="8.6">\1</font>', text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)  # links -> text
    return text


def make_table(rows: list[list[str]], width: float) -> Table:
    data = [[Paragraph(inline(c), STYLES["cellhead"]) for c in rows[0]]]
    for row in rows[1:]:
        data.append([Paragraph(inline(c), STYLES["cell"]) for c in row])
    # repeatRows keeps the header on every page if a long table splits.
    table = Table(data, colWidths=[width / len(rows[0])] * len(rows[0]),
                  repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), ACCENT),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, CODE_BG]),
    ]))
    return table


def title_page(title: str, meta: str) -> list:
    """A clean book-style title page."""
    flow = [
        Spacer(1, 2.3 * inch),
        Paragraph(inline(title or "Syrudas AI"), STYLES["title"]),
        Spacer(1, 0.22 * inch),
        HRFlowable(width="35%", thickness=0.8, color=BORDER, hAlign="CENTER"),
        Spacer(1, 0.18 * inch),
    ]
    if meta:
        flow.append(Paragraph(inline(meta), STYLES["meta"]))
    return flow


def split_markdown(md: str):
    """Return (title, meta, [(section_heading, section_lines), ...])."""
    title_text = ""
    meta_text = ""
    sections: list[tuple[str, list[str]]] = []
    current: list | None = None
    for line in md.splitlines():
        if line.startswith("## "):
            if current is not None:
                sections.append((current[0], current[1]))
            current = [line[3:].strip(), []]
        elif current is None:
            if line.startswith("# "):
                title_text = line[2:].strip()
            elif line.startswith("**Version"):
                meta_text = line.strip("*")
        else:
            current[1].append(line)
    if current is not None:
        sections.append((current[0], current[1]))
    return title_text, meta_text, sections


def styles_for(scale: float = 1.0) -> dict:
    """Paragraph styles with body/bullet leading scaled for a runt chapter."""
    if abs(scale - 1.0) < 1e-6:
        return STYLES
    st = dict(STYLES)
    base = dict(BASE)
    base["leading"] = BASE["leading"] * scale
    st["body"] = ParagraphStyle(
        "body", spaceAfter=STYLES["body"].spaceAfter * scale,
        allowWidows=1, allowOrphans=1, **base)
    st["bullet"] = ParagraphStyle(
        "bullet", leftIndent=16, bulletIndent=4,
        spaceAfter=STYLES["bullet"].spaceAfter * scale,
        allowWidows=1, allowOrphans=1, **base)
    return st


def build_section_flowables(heading: str, lines: list[str], text_width: float,
                            styles: dict) -> list:
    """Build the flowables for one chapter/section (starts with its heading)."""
    story = [
        Paragraph(inline(heading), styles["h1"]),
        HRFlowable(width="100%", thickness=0.8, color=BORDER,
                   spaceBefore=2, spaceAfter=8),
    ]
    i = 0
    para: list[str] = []

    def flush_para():
        if para:
            story.append(Paragraph(inline(" ".join(para)), styles["body"]))
            para.clear()

    while i < len(lines):
        stripped = lines[i].strip()

        if stripped.startswith("```"):
            flush_para()
            block = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                block.append(lines[i])
                i += 1
            # a diagram split down the middle is unreadable; keep code blocks
            # whole (KeepTogether degrades to a normal split if it exceeds a page)
            story.append(KeepTogether(XPreformatted(
                esc("\n".join(block).translate(BOX_TO_ASCII)), styles["code"])))
        elif stripped == "{{CONTENTS}}":
            flush_para()
            toc = TableOfContents()
            toc.levelStyles = [STYLES["toc"]]
            toc.dotsMinLevel = 0
            story.append(toc)
        elif stripped.startswith("|"):
            flush_para()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            i -= 1
            if rows:
                # Long tables split with the header repeated (repeatRows=1)
                # rather than jumping whole to the next page.
                story.append(Spacer(1, 2))
                story.append(make_table(rows, text_width))
                story.append(Spacer(1, 5))
        elif re.match(r"^(-|\d+\.)\s+", stripped):
            flush_para()
            m = re.match(r"^(-|\d+\.)\s+(.*)$", stripped)
            marker = "•" if m.group(1) == "-" else m.group(1)
            body = [m.group(2)]
            while (i + 1 < len(lines) and lines[i + 1].startswith("   ")
                   and lines[i + 1].strip()):
                i += 1
                body.append(lines[i].strip())
            story.append(Paragraph(inline(" ".join(body)), styles["bullet"],
                                   bulletText=marker))
        elif stripped == "---":
            flush_para()
            story.append(Spacer(1, 2))
            story.append(HRFlowable(width="100%", thickness=0.6, color=BORDER))
            story.append(Spacer(1, 4))
        elif not stripped:
            flush_para()
        else:
            para.append(stripped)
        i += 1
    flush_para()
    return story


def measure_flowables(flowables: list, width: float) -> float | None:
    """Approximate total height of a section's flowables in the frame."""
    total = 0.0
    for flow in flowables:
        if isinstance(flow, KeepTogether):
            # KeepTogether.wrap needs a live canvas; measure its contents.
            inner = getattr(flow, "_content", None) or []
            sub = measure_flowables(inner, width)
            if sub is None:
                return None
            total += sub + flow.getSpaceBefore() + flow.getSpaceAfter()
            continue
        try:
            _w, h = flow.wrap(width, 10000)
        except Exception:
            return None
        total += h + flow.getSpaceBefore() + flow.getSpaceAfter()
    return total


def choose_scale(heading: str, lines: list[str], width: float,
                 frame_height: float) -> float:
    """Tighten a chapter slightly when its last page would be a runt."""
    if any("{{CONTENTS}}" in line for line in lines):
        return 1.0
    flow = build_section_flowables(heading, lines, width, STYLES)
    height = measure_flowables(flow, width)
    if not height:
        return 1.0
    pages = math.ceil(height / frame_height)
    if pages <= 1:
        return 1.0
    fill = (height - (pages - 1) * frame_height) / frame_height
    if fill >= RUNT_FILL:
        return 1.0
    for scale in RUNT_SCALES:
        if scale < RUNT_MIN_SCALE:
            break
        st = styles_for(scale)
        candidate = build_section_flowables(heading, lines, width, st)
        h2 = measure_flowables(candidate, width)
        if h2 is not None and math.ceil(h2 / frame_height) <= pages - 1:
            return scale
    return 1.0


class WhitepaperDoc(SimpleDocTemplate):
    """Book-style template: running headers, footer page numbers, TOC."""

    def __init__(self, *args, chapter_starts=None, **kwargs):
        super().__init__(*args, **kwargs)
        # page number -> chapter/section title that begins on that page.
        # Populated by a probe layout pass, then used for running headers.
        self.chapter_starts = dict(chapter_starts or {})
        self._pass_chapters: dict[int, str] = {}

    def afterFlowable(self, flowable) -> None:
        if isinstance(flowable, Paragraph) and flowable.style.name == "h1":
            text = flowable.getPlainText()
            self._pass_chapters[self.page] = text
            if text != "Contents":  # a contents page listing itself is noise
                self.notify("TOCEntry", (0, text, self.page))

    def chapter_for(self, page: int) -> str:
        candidates = [p for p in self.chapter_starts if p <= page]
        if not candidates:
            return ""
        return self.chapter_starts[max(candidates)]

    def draw_title_page(self, canvas, doc) -> None:
        # A new build pass starts here; reset the chapter-start map.
        self._pass_chapters = {}

    def draw_page(self, canvas, doc) -> None:
        canvas.saveState()
        # Running header (all pages except the title page).
        canvas.setFont("Helvetica", 8.5)
        canvas.setFillColor(DIM)
        header_y = letter[1] - 0.42 * inch
        canvas.drawString(MARGIN, header_y, "Syrudas AI — Whitepaper")
        chapter = doc.chapter_for(doc.page)
        # Chapter-opening pages carry the heading itself; skip the running
        # chapter title there so it is not repeated twice on one page.
        if chapter and doc.page not in doc.chapter_starts:
            canvas.drawRightString(letter[0] - MARGIN, header_y, chapter)
        canvas.setStrokeColor(BORDER)
        canvas.setLineWidth(0.5)
        canvas.line(MARGIN, header_y - 6, letter[0] - MARGIN, header_y - 6)
        # Page number, centred in the footer like a book folio.
        canvas.setFont("Helvetica", 9)
        canvas.setFillColor(DIM)
        canvas.drawCentredString(letter[0] / 2, 0.45 * inch, str(doc.page))
        canvas.restoreState()


def main() -> int:
    source = SRC.read_text(encoding="utf-8").replace("{{VERSION}}", APP_VERSION)
    text_width = letter[0] - 2 * MARGIN
    content_width = text_width - FRAME_PADDING
    frame_height = letter[1] - TOP_MARGIN - BOTTOM_MARGIN - FRAME_PADDING

    title_text, meta_text, sections = split_markdown(source)
    scales = {
        heading: choose_scale(heading, lines, content_width, frame_height)
        for heading, lines in sections
    }

    def make_story():
        story = list(title_page(title_text, meta_text))
        for heading, lines in sections:
            story.append(PageBreak())
            story.extend(build_section_flowables(
                heading, lines, content_width, styles_for(scales[heading])))
        return story

    def build(target, chapter_starts=None):
        doc = WhitepaperDoc(
            str(target), pagesize=letter,
            leftMargin=MARGIN, rightMargin=MARGIN,
            topMargin=TOP_MARGIN, bottomMargin=BOTTOM_MARGIN,
            title="Syrudas AI: A Local-First AI Workspace with Pluggable Model Providers",
            author="Len",
            chapter_starts=chapter_starts,
        )
        # multiBuild: the contents page needs page numbers that only exist after
        # a first pass, so the document is laid out repeatedly until they settle
        doc.multiBuild(make_story(), onFirstPage=doc.draw_title_page,
                       onLaterPages=doc.draw_page)
        return doc

    # Pass 1 (temp file): collect which page each chapter/section starts on.
    # Headers are drawn outside the text frame, so the page breaks in the final
    # pass are identical and the map stays exact.
    with tempfile.TemporaryDirectory() as tmp:
        probe = build(Path(tmp) / "probe.pdf")
        chapter_starts = dict(probe._pass_chapters)
    build(OUT, chapter_starts=chapter_starts)
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
