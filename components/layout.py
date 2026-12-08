"""Shared layout helpers, route constants, centralized themes, and CSS loading."""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Any, Literal
import streamlit as st

APP_TITLE = "Smart Study Planner"
APP_TAGLINE = "Plan smarter. Study better. Achieve more."
APP_VERSION = "v1.0"

BASE_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = BASE_DIR / "assets"
STYLES_PATH = ASSETS_DIR / "styles.css"
LOGO_PATH = ASSETS_DIR / "logo.svg"
ICON_PATH = ASSETS_DIR / "icon.svg"

PAGE_ROUTES: dict[str, str] = {
    "dashboard": "pages/dashboard.py",
    "subjects": "pages/subjects.py",
    "schedule": "pages/schedule.py",
    "focus_zone": "pages/focus_zone.py",
    "progress": "pages/progress.py",
    "settings": "pages/settings.py",
}

VALID_TONES = {"neutral", "accent", "success", "warning", "error"}

ThemeMode = Literal["light", "dark"]

THEME_PALETTES: dict[ThemeMode, dict[str, Any]] = {
    "light": {
        "name": "Warm Light",
        "bg_main": "#FAF9F6",
        "bg_sidebar": "#F3F1EC",
        "bg_card": "#FFFFFF",
        "bg_subtle": "#F8FAFC",
        "accent": "#4F46E5",
        "accent_hover": "#4338CA",
        "accent_soft": "#EEF2FF",
        "accent_border": "#C7D2FE",
        "text_primary": "#1E1B4B",
        "text_secondary": "#64748B",
        "border": "#E5E7EB",
        "grid": "#F1F5F9",
        "success": "#10B981",
        "success_soft": "#ECFDF5",
        "success_text": "#065F46",
        "success_border": "#A7F3D0",
        "warning": "#F59E0B",
        "warning_soft": "#FFFBEB",
        "warning_text": "#92400E",
        "warning_border": "#FDE68A",
        "error": "#EF4444",
        "error_soft": "#FEF2F2",
        "error_text": "#991B1B",
        "error_border": "#FECACA",
        "shadow_sm": "0 1px 2px rgba(30, 27, 75, 0.05)",
        "shadow_md": "0 6px 18px rgba(30, 27, 75, 0.08)",
        "focus_ring": "0 0 0 3px rgba(79, 70, 229, 0.28)",
        "chart_planned": "#C7D2FE",
        "chart_actual": "#4F46E5",
        "chart_line": "#4338CA",
        "chart_fill": "rgba(79, 70, 229, 0.10)",
        "chart_empty": "#E5E7EB",
        "chart_pie_border": "#FFFFFF",
        "heatmap_colors": ["#FAF9F6", "#F1F5F9", "#E0E7FF", "#A5B4FC", "#6366F1", "#4338CA"],
    },
    "dark": {
        "name": "Dark Indigo",
        "bg_main": "#0F172A",
        "bg_sidebar": "#111827",
        "bg_card": "#1E293B",
        "bg_subtle": "#172033",
        "accent": "#818CF8",
        "accent_hover": "#6366F1",
        "accent_soft": "rgba(129, 140, 248, 0.16)",
        "accent_border": "rgba(129, 140, 248, 0.38)",
        "text_primary": "#F8FAFC",
        "text_secondary": "#94A3B8",
        "border": "#334155",
        "grid": "#263348",
        "success": "#34D399",
        "success_soft": "rgba(52, 211, 153, 0.14)",
        "success_text": "#6EE7B7",
        "success_border": "rgba(52, 211, 153, 0.36)",
        "warning": "#FBBF24",
        "warning_soft": "rgba(251, 191, 36, 0.14)",
        "warning_text": "#FDE68A",
        "warning_border": "rgba(251, 191, 36, 0.36)",
        "error": "#F87171",
        "error_soft": "rgba(248, 113, 113, 0.14)",
        "error_text": "#FCA5A5",
        "error_border": "rgba(248, 113, 113, 0.36)",
        "shadow_sm": "0 1px 3px rgba(2, 6, 23, 0.35)",
        "shadow_md": "0 8px 22px rgba(2, 6, 23, 0.45)",
        "focus_ring": "0 0 0 3px rgba(129, 140, 248, 0.40)",
        "chart_planned": "#475569",
        "chart_actual": "#818CF8",
        "chart_line": "#A5B4FC",
        "chart_fill": "rgba(129, 140, 248, 0.16)",
        "chart_empty": "#334155",
        "chart_pie_border": "#1E293B",
        "heatmap_colors": ["#0F172A", "#1E293B", "#312E81", "#4338CA", "#6366F1", "#818CF8"],
    },
}


def get_active_theme_mode() -> ThemeMode:
    """Return the active native Streamlit theme type ('light' or 'dark')."""
    try:
        theme_type = getattr(st.context.theme, "type", None)
    except Exception:
        theme_type = None
    return "dark" if theme_type == "dark" else "light"


def get_theme_tokens(mode: str | None = None) -> dict[str, Any]:
    """Return centralized design tokens for the active or requested theme mode."""
    resolved: ThemeMode = "dark" if (mode or get_active_theme_mode()) == "dark" else "light"
    return THEME_PALETTES[resolved]


def build_theme_css_vars(mode: ThemeMode) -> str:
    """Generate CSS custom-property definitions for the given theme mode."""
    t = THEME_PALETTES[mode]
    return "\n".join(
        [
            ":root {",
            f"  --ssp-bg-main: {t['bg_main']};",
            f"  --ssp-bg-sidebar: {t['bg_sidebar']};",
            f"  --ssp-bg-card: {t['bg_card']};",
            f"  --ssp-bg-subtle: {t['bg_subtle']};",
            f"  --ssp-accent: {t['accent']};",
            f"  --ssp-accent-hover: {t['accent_hover']};",
            f"  --ssp-accent-soft: {t['accent_soft']};",
            f"  --ssp-accent-border: {t['accent_border']};",
            f"  --ssp-text-primary: {t['text_primary']};",
            f"  --ssp-text-secondary: {t['text_secondary']};",
            f"  --ssp-border: {t['border']};",
            f"  --ssp-success: {t['success']};",
            f"  --ssp-success-soft: {t['success_soft']};",
            f"  --ssp-success-text: {t['success_text']};",
            f"  --ssp-success-border: {t['success_border']};",
            f"  --ssp-warning: {t['warning']};",
            f"  --ssp-warning-soft: {t['warning_soft']};",
            f"  --ssp-warning-text: {t['warning_text']};",
            f"  --ssp-warning-border: {t['warning_border']};",
            f"  --ssp-error: {t['error']};",
            f"  --ssp-error-soft: {t['error_soft']};",
            f"  --ssp-error-text: {t['error_text']};",
            f"  --ssp-error-border: {t['error_border']};",
            f"  --ssp-shadow-sm: {t['shadow_sm']};",
            f"  --ssp-shadow-md: {t['shadow_md']};",
            f"  --ssp-focus-ring: {t['focus_ring']};",
            "}",
        ]
    )


def render_html_block(markup: str) -> None:
    """Render sanitized HTML via st.markdown without blank lines or indented code blocks."""
    compact = "\n".join(line.strip() for line in markup.splitlines() if line.strip())
    st.markdown(compact, unsafe_allow_html=True)


def load_styles(css_path: Path = STYLES_PATH) -> None:
    """Inject centralized design tokens and application stylesheet synchronized to native theme."""
    mode = get_active_theme_mode()
    css_parts: list[str] = []
    if css_path.is_file():
        css_parts.append(css_path.read_text(encoding="utf-8"))
    if mode == "dark":
        css_parts.append(build_theme_css_vars("dark"))
    if css_parts:
        st.markdown(f"<style>\n{chr(10).join(css_parts)}\n</style>", unsafe_allow_html=True)


def status_pill_html(label: str, tone: str = "neutral") -> str:
    """Return sanitized HTML for a semantic status pill."""
    safe_tone = tone if tone in VALID_TONES else "neutral"
    return f'<span class="ssp-pill ssp-pill--{safe_tone}">{escape(label)}</span>'


def render_page_header(
    title: str,
    subtitle: str,
    badge: str | None = None,
    badge_tone: str = "accent",
) -> None:
    """Render a standardized page header with optional status badge."""
    load_styles()
    pill = status_pill_html(badge, tone=badge_tone) if badge else ""
    render_html_block(
        f"""
        <header class="ssp-page-header ssp-fade-in">
            <div class="ssp-page-title-row">
                <h1 class="ssp-page-title">{escape(title)}</h1>
                {pill}
            </div>
            <p class="ssp-page-subtitle">{escape(subtitle)}</p>
        </header>
        """
    )


def render_section_header(title: str, subtitle: str | None = None) -> None:
    """Render a consistent section heading with optional muted subtitle."""
    sub_html = (
        f'<p class="ssp-section-subtitle">{escape(subtitle)}</p>' if subtitle else ""
    )
    render_html_block(
        f"""
        <div class="ssp-section-header">
            <h2 class="ssp-section-title">{escape(title)}</h2>
            {sub_html}
        </div>
        """
    )
