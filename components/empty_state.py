"""Reusable empty-state card component with accessible vector icons."""

from __future__ import annotations

from html import escape
from components.layout import render_html_block

_SVG_WRAP = (
    '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
    'stroke-linejoin="round" aria-hidden="true">{paths}</svg>'
)

EMPTY_ICONS: dict[str, str] = {
    "calendar": _SVG_WRAP.format(
        paths=(
            '<rect x="3" y="4" width="18" height="18" rx="2" ry="2"/>'
            '<line x1="16" y1="2" x2="16" y2="6"/>'
            '<line x1="8" y1="2" x2="8" y2="6"/>'
            '<line x1="3" y1="10" x2="21" y2="10"/>'
        )
    ),
    "book": _SVG_WRAP.format(
        paths=(
            '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/>'
            '<path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/>'
        )
    ),
    "clock": _SVG_WRAP.format(
        paths='<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>'
    ),
    "chart": _SVG_WRAP.format(
        paths=(
            '<line x1="18" y1="20" x2="18" y2="10"/>'
            '<line x1="12" y1="20" x2="12" y2="4"/>'
            '<line x1="6" y1="20" x2="6" y2="14"/>'
        )
    ),
    "flag": _SVG_WRAP.format(
        paths=(
            '<path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1z"/>'
            '<line x1="4" y1="22" x2="4" y2="15"/>'
        )
    ),
    "sparkles": _SVG_WRAP.format(
        paths=(
            '<path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9'
            'a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12'
            'l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/>'
        )
    ),
}


def render_empty_state(
    title: str,
    description: str,
    icon_key: str = "calendar",
    hint: str | None = None,
) -> None:
    """Render an honest, accessible empty-state placeholder card."""
    icon_svg = EMPTY_ICONS.get(icon_key, EMPTY_ICONS["calendar"])
    hint_html = f'<p class="ssp-empty-hint">{escape(hint)}</p>' if hint else ""
    render_html_block(
        f"""
        <div class="ssp-empty-state ssp-fade-in">
            <div class="ssp-empty-icon" aria-hidden="true">{icon_svg}</div>
            <h3 class="ssp-empty-title">{escape(title)}</h3>
            <p class="ssp-empty-desc">{escape(description)}</p>
            {hint_html}
        </div>
        """
    )
