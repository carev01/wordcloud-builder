"""Images and files: word clouds as PNG and SVG, a PDF with the three clouds and the summary,
and the summary as CSV and XLSX.

One colour scale is shared by the three clouds: colour encodes how often a term occurs per 10,000
counted words, on a single-hue ramp from light to dark. Size is relative within each cloud.
"""

from __future__ import annotations

import csv
import io
from datetime import date

from matplotlib import font_manager

from cwc.views import VendorCloud, VendorSummary

# One hue, light to dark (reference sequential ramp; the lightest steps are skipped so words stay readable).
RAMP = ["#6da7ec", "#5598e7", "#3987e5", "#2a78d6", "#256abf", "#1c5cab", "#184f95", "#104281", "#0b3468"]
PAPER = "#fcfcfb"
INK = "#16202e"
MUTED = "#5c6b7e"
VENDOR_COLOURS = {"veeam": "#2F855A", "cohesity": "#C05621", "rubrik": "#2B6CB0", "commvault": "#A0328C"}  # identity only, always with a label


def _font() -> str:
    return font_manager.findfont("DejaVu Sans:bold")


def scale_max(clouds: list[VendorCloud]) -> float:
    return max((t.rate for c in clouds for t in c.terms), default=1.0) or 1.0


def colour_for(rate: float, top: float) -> str:
    """Ramp step for a rate. Square-root scale: the few very frequent words would otherwise take every dark step."""
    share = (max(rate, 0.0) / top) ** 0.5 if top else 0.0
    return RAMP[min(int(share * len(RAMP)), len(RAMP) - 1)]


def _wordcloud(cloud: VendorCloud, top: float, width: int, height: int):
    from wordcloud import WordCloud

    rates = {t.term: t.rate for t in cloud.terms}

    def colour(word, **_):
        return colour_for(rates.get(word, 0.0), top)

    wc = WordCloud(
        width=width, height=height, background_color=PAPER, font_path=_font(), prefer_horizontal=1.0,
        max_words=len(cloud.terms) or 1, relative_scaling=0.3, min_font_size=10, max_font_size=height // 5, margin=6,
        collocations=False, normalize_plurals=False, random_state=7, color_func=colour,
    )
    return wc.generate_from_frequencies({t.term: max(t.weight, 1) for t in cloud.terms})


def cloud_png(cloud: VendorCloud, top: float, width: int = 1200, height: int = 800) -> bytes:
    if not cloud.terms:
        return _empty_png(width, height)
    buffer = io.BytesIO()
    _wordcloud(cloud, top, width, height).to_image().save(buffer, format="PNG")
    return buffer.getvalue()


def _embedded_font(characters: str) -> str:
    """The glyphs these words need, as a base64 TrueType subset for an @font-face rule (a few kilobytes)."""
    import base64

    from fontTools import subset
    from fontTools.ttLib import TTFont

    font = TTFont(_font())
    options = subset.Options()
    options.layout_features = ["kern"]
    options.name_IDs = [1, 2]
    options.notdef_outline = True
    options.drop_tables += ["FFTM"]  # FontForge timestamp table: not needed, and the subsetter warns about it
    subsetter = subset.Subsetter(options)
    subsetter.populate(text=characters + " ")
    subsetter.subset(font)
    buffer = io.BytesIO()
    font.save(buffer)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def cloud_svg(cloud: VendorCloud, top: float, width: int = 900, height: int = 680) -> str:
    """The cloud as SVG text elements, laid out exactly like the PNG.

    The glyphs travel inside the file (a small font subset), so it looks the same on every machine,
    and each word also carries the width the layout gave it (`textLength`), so it still fits its slot
    if a viewer ignores embedded fonts.
    """
    from html import escape

    from PIL import ImageFont

    if not cloud.terms:
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img">'
                f'<text x="50%" y="50%" text-anchor="middle" fill="{MUTED}" font-size="20">No terms for these settings</text></svg>')
    wc = _wordcloud(cloud, top, width, height)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="Word cloud for {escape(cloud.name)}" font-family="CloudFace, DejaVu Sans, Verdana, sans-serif" font-weight="700">',
        "<style>@font-face{font-family:'CloudFace';font-weight:700;src:url(data:font/ttf;base64,"
        + _embedded_font("".join(sorted({ch for t in cloud.terms for ch in t.term})))
        + ") format('truetype');}</style>",
        f'<rect width="100%" height="100%" fill="{PAPER}"/>',
    ]
    fonts: dict[int, ImageFont.FreeTypeFont] = {}
    for (word, _freq), size, (row, column), _orientation, colour in wc.layout_:
        font = fonts.setdefault(size, ImageFont.truetype(_font(), size))
        ascent, _descent = font.getmetrics()
        length = font.getlength(word)
        # same arithmetic as the library's own SVG writer: the layout position is the top-left of the
        # inked box, so the glyph offsets are taken out to find the text origin on the baseline
        _size, (offset_x, offset_y) = font.font.getsize(word)
        parts.append(
            f'<text x="{column - offset_x}" y="{row + ascent - offset_y}" font-size="{size}" textLength="{length:.1f}" lengthAdjust="spacingAndGlyphs" '
            f'fill="{colour}">{escape(word)}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def _empty_png(width: int, height: int) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), PAPER).save(buffer, format="PNG")
    return buffer.getvalue()


def clouds_pdf(clouds: list[VendorCloud], summaries: list[VendorSummary], settings: str, window: tuple[date, date]) -> bytes:
    """A PDF that explains itself: the three clouds, the window and settings, then the summary table."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages
    from PIL import Image

    top = scale_max(clouds)
    buffer = io.BytesIO()
    with PdfPages(buffer) as pdf:
        fig = plt.figure(figsize=(11.69, 8.27))  # A4 landscape
        fig.patch.set_facecolor("white")
        fig.text(0.04, 0.94, "Competitive messaging word clouds", fontsize=18, fontweight="bold", color=INK)
        fig.text(0.04, 0.905, f"Blog posts and press releases from {window[0]:%d %b %Y} to {window[1]:%d %b %Y}. {settings}.",
                 fontsize=8.5, color=MUTED, wrap=True)
        # up to three clouds share one row; four or more go on two rows
        columns = len(clouds) if len(clouds) <= 3 else (len(clouds) + 1) // 2
        rows_count = 1 if len(clouds) <= 3 else 2
        cell_w, cell_h = 0.92 / columns, 0.70 / rows_count
        for i, cloud in enumerate(clouds):
            column, row = i % columns, i // columns
            ax = fig.add_axes([0.04 + column * cell_w, 0.15 + (rows_count - 1 - row) * cell_h, cell_w - 0.02, cell_h - 0.05])
            shape = (900, 1100) if rows_count == 1 else (1200, 640)
            ax.imshow(Image.open(io.BytesIO(cloud_png(cloud, top, *shape))))
            ax.set_axis_off()
            ax.set_title(f"{cloud.name}  ({cloud.documents:,} pages)", fontsize=12, fontweight="bold", color=INK, loc="left")
        fig.text(0.04, 0.09, "Size: how often the term occurs within that vendor (at most 5 occurrences counted per page). "
                             "Colour, same scale in all three: occurrences per 10,000 counted words, light = fewer, dark = more.",
                 fontsize=8, color=MUTED)
        pdf.savefig(fig)
        plt.close(fig)

        fig = plt.figure(figsize=(11.69, 8.27))
        fig.text(0.04, 0.94, "Summary", fontsize=18, fontweight="bold", color=INK)
        step = 0.94 / max(len(summaries), 3)
        for i, s in enumerate(summaries):
            x = 0.04 + i * step
            fig.text(x, 0.89, s.name, fontsize=13, fontweight="bold", color=INK)
            lines = [f"{s.pages:,} pages, {s.blog_posts:,} blog posts", f"{s.words:,} counted words", ""]
            lines += ["Top terms (per 10,000 words; pages)"]
            width = 30 if len(summaries) <= 3 else 22
            lines += [f"  {term:<{width}.{width}} {rate:7.1f}  {pages:5d}" for term, rate, pages in s.top_terms]
            lines += ["", "Most distinctive"]
            lines += [f"  {term}" for term, _ in s.distinctive]
            fig.text(x, 0.86, "\n".join(lines), fontsize=7.2 if len(summaries) <= 3 else 6.2, color=INK, family="monospace", va="top", wrap=True)
        pdf.savefig(fig)
        plt.close(fig)
    return buffer.getvalue()


SUMMARY_HEADER = ["vendor", "section", "item", "value", "pages"]


def summary_rows(summaries: list[VendorSummary]) -> list[list]:
    rows: list[list] = []
    for s in summaries:
        rows.append([s.name, "totals", "pages", s.pages, ""])
        rows.append([s.name, "totals", "blog posts in window", s.blog_posts, ""])
        rows.append([s.name, "totals", "counted words", s.words, ""])
        rows += [[s.name, "pages by type", name, count, ""] for name, count in s.pages_by_type.items()]
        rows += [[s.name, "top terms (per 10,000 words)", term, round(rate, 2), pages] for term, rate, pages in s.top_terms]
        rows += [[s.name, "distinctive terms (score)", term, round(score, 2), ""] for term, score in s.distinctive]
    return rows


def summary_csv(summaries: list[VendorSummary]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(SUMMARY_HEADER)
    writer.writerows(summary_rows(summaries))
    return buffer.getvalue()


def summary_xlsx(summaries: list[VendorSummary]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    book = Workbook()
    sheet = book.active
    sheet.title = "Summary"
    sheet.append(SUMMARY_HEADER)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in summary_rows(summaries):
        sheet.append(row)
    for column, width in zip("ABCDE", (14, 30, 44, 12, 10)):
        sheet.column_dimensions[column].width = width
    sheet.freeze_panes = "A2"
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()
