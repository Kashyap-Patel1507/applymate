"""HTML (Jinja2) -> PDF with WeasyPrint; Playwright/Chromium print-to-PDF as fallback.
Text stays real and selectable in both."""
from __future__ import annotations

import io
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from pypdf import PdfReader

from ..logging_setup import get_logger

log = get_logger("render")


class RenderError(Exception):
    pass


def env(templates_dir: Path) -> Environment:
    return Environment(loader=FileSystemLoader(str(templates_dir)),
                       autoescape=select_autoescape(["html"]), trim_blocks=True, lstrip_blocks=True)


def render_html(templates_dir: Path, name: str, ctx: dict) -> str:
    return env(templates_dir).get_template(name).render(**ctx)


def html_to_pdf(html: str, base_url: str | None = None) -> bytes:
    try:
        from weasyprint import HTML
        return HTML(string=html, base_url=base_url).write_pdf()
    except Exception as e:  # missing system libs (pango) etc.
        log.warning("weasyprint failed; trying playwright", extra={"data": {"err": str(e)[:200]}})
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.set_content(html, wait_until="load")
            pdf = page.pdf(format="Letter", print_background=False, prefer_css_page_size=True)
            browser.close()
            return pdf
    except Exception as e:
        raise RenderError(f"no PDF renderer available (install WeasyPrint system libs or "
                          f"`pip install playwright && playwright install chromium`): {e}") from e


def page_count(pdf: bytes) -> int:
    return len(PdfReader(io.BytesIO(pdf)).pages)


def pdf_text(pdf: bytes) -> str:
    return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(pdf)).pages)


def last_page_fill(pdf: bytes) -> float:
    """How far down the last page its text goes: 0 is the top, 1 the bottom."""
    page = PdfReader(io.BytesIO(pdf)).pages[-1]
    low = [float(page.mediabox.height)]

    def seen(text, cm, tm, *_):
        if text.strip():
            low.append(tm[4] * cm[1] + tm[5] * cm[3] + cm[5])
    page.extract_text(visitor_text=seen)
    return 1 - min(low) / float(page.mediabox.height)
