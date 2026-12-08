"""Sidebar branding, active-timer indicator, and minimal application footer."""

from html import escape
import streamlit as st
from components.layout import (
    APP_TAGLINE,
    APP_TITLE,
    APP_VERSION,
    ICON_PATH,
    LOGO_PATH,
    PAGE_ROUTES,
    render_html_block,
    status_pill_html,
)
from planner.pomodoro import PomodoroTimer, TimerMode, TimerStatus


def render_sidebar_branding() -> None:
    """Render the application logo and crisp theme-aware sidebar brand text."""
    if ICON_PATH.is_file():
        st.logo(str(ICON_PATH), size="large")
    elif LOGO_PATH.is_file():
        st.logo(str(LOGO_PATH), size="large")

    with st.sidebar:
        render_html_block(
            f"""
            <div class="ssp-sidebar-brand">
                <p class="ssp-sidebar-title">{escape(APP_TITLE)}</p>
                <p class="ssp-sidebar-tagline">{escape(APP_TAGLINE)}</p>
            </div>
            """
        )


def render_sidebar_timer_status(
    timer: PomodoroTimer | None,
    subject_name: str | None = None,
) -> None:
    """Display a lightweight active/completed timer summary in the sidebar."""
    if timer is None or timer.status == TimerStatus.IDLE:
        return

    tone = {
        TimerStatus.RUNNING: "accent",
        TimerStatus.PAUSED: "warning",
        TimerStatus.COMPLETED: "success",
    }.get(timer.status, "neutral")
    status_pill = status_pill_html(timer.status.value.title(), tone=tone)
    remaining = timer.formatted_remaining()
    mode_label = timer.mode.display_label
    subj_line = (
        f"Subject: {subject_name}"
        if timer.mode == TimerMode.FOCUS and subject_name
        else mode_label
    )

    with st.sidebar:
        render_html_block(
            f"""
            <div class="ssp-card" style="padding: 0.75rem 0.9rem; margin-top: 0.75rem; margin-bottom: 0.45rem;">
                <div class="ssp-card-header" style="margin-bottom: 0.3rem;">
                    <strong style="font-size: 0.84rem; color: var(--ssp-text-primary);">{escape(mode_label)}</strong>
                    {status_pill}
                </div>
                <p style="font-size: 1.2rem; font-weight: 700; font-variant-numeric: tabular-nums; margin: 0 0 0.2rem 0; color: var(--ssp-text-primary);">
                    {escape(remaining)}
                </p>
                <p style="font-size: 0.78rem; color: var(--ssp-text-secondary); margin: 0; overflow-wrap: anywhere;">
                    {escape(subj_line)}
                </p>
            </div>
            """
        )
        if st.button(
            "Open Focus Zone",
            icon=":material/timer:",
            width="stretch",
            key="sidebar_open_focus_zone",
        ):
            st.switch_page(PAGE_ROUTES["focus_zone"])


def render_sidebar_footer() -> None:
    """Render a minimal, non-intrusive application footer."""
    with st.sidebar:
        render_html_block(
            f"""
            <div class="ssp-sidebar-footer">
                <strong>{escape(APP_TITLE)}</strong>
                <span>{escape(APP_VERSION)} &middot; Study Productivity</span><br/>
                <span>Local-first &middot; Private SQLite</span>
            </div>
            """
        )
