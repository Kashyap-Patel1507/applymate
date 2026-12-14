"""Tiny, safe Markdown -> HTML for job descriptions (untrusted text from employers).
Everything is HTML-escaped first; only headings, lists, bold/italic and links are produced."""
from __future__ import annotations

import html
import re

LINK_RX = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def _inline(s: str) -> str:
    s = html.escape(s, quote=True)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?![*\w])", r"<em>\1</em>", s)
    s = LINK_RX.sub(lambda m: f'<a href="{m.group(2)}" rel="noopener noreferrer nofollow" target="_blank">{m.group(1)}</a>', s)
    return s


def render(md: str) -> str:
    out: list[str] = []
    in_list = False
    para: list[str] = []

    def flush_para():
        if para:
            out.append("<p>" + " ".join(_inline(x) for x in para) + "</p>")
            para.clear()

    for raw in (md or "").splitlines():
        line = raw.rstrip()
        m_h = re.match(r"^(#{1,6})\s+(.*)$", line)
        m_li = re.match(r"^\s*(?:[-*•]|\d+[.)])\s+(.*)$", line)
        if m_h:
            flush_para()
            if in_list:
                out.append("</ul>")
                in_list = False
            lvl = min(6, len(m_h.group(1)) + 2)
            out.append(f"<h{lvl}>{_inline(m_h.group(2))}</h{lvl}>")
        elif m_li:
            flush_para()
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(m_li.group(1))}</li>")
        elif not line.strip():
            flush_para()
            if in_list:
                out.append("</ul>")
                in_list = False
        elif line.strip() == "---":
            flush_para()
            out.append("<hr>")
        else:
            if in_list:
                out.append("</ul>")
                in_list = False
            para.append(line.strip())
    flush_para()
    if in_list:
        out.append("</ul>")
    return "\n".join(out)
