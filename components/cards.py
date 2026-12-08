"""Reusable card components for heroes, metrics, subjects, exams, and summaries."""

from html import escape
import re
from components.layout import get_theme_tokens, render_html_block, status_pill_html
from planner.models import Subject

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _safe_hex_color(color: str | None, fallback: str | None = None) -> str:
    """Validate a 6-digit hex color before placing it inside inline styles."""
    if color and HEX_COLOR_RE.match(color):
        return color
    return fallback or str(get_theme_tokens()["accent"])


def _render_html(markup: str) -> None:
    """Render sanitized HTML via shared layout helper."""
    render_html_block(markup)


def format_exam_countdown(days_remaining: int) -> tuple[str, str]:
    """Return (badge_label, semantic_tone) for an exam countdown."""
    if days_remaining < 0:
        return "Exam Passed", "neutral"
    if days_remaining == 0:
        return "Exam Today", "error"
    if days_remaining == 1:
        return "1 day left", "warning"
    if days_remaining <= 7:
        return f"{days_remaining} days left", "warning"
    return f"{days_remaining} days left", "accent"


def render_hero_banner(
    title: str,
    tagline: str,
    description: str,
    badge: str | None = None,
) -> None:
    """Render the Dashboard motivational hero banner."""
    pill = status_pill_html(badge, tone="accent") if badge else ""
    _render_html(
        f"""
        <section class="ssp-hero ssp-fade-in">
            {pill}
            <h2 class="ssp-hero-title">{escape(title)}</h2>
            <p class="ssp-hero-tagline">{escape(tagline)}</p>
            <p class="ssp-hero-desc">{escape(description)}</p>
        </section>
        """
    )


def render_metric_card(label: str, value: str, hint: str) -> None:
    """Render a clean KPI metric card with tabular figures."""
    _render_html(
        f"""
        <div class="ssp-metric-card ssp-fade-in">
            <p class="ssp-metric-label">{escape(label)}</p>
            <p class="ssp-metric-value">{escape(value)}</p>
            <p class="ssp-metric-hint">{escape(hint)}</p>
        </div>
        """
    )


def render_info_card(
    title: str,
    body: str,
    badge: str | None = None,
    badge_tone: str = "neutral",
    dot_color: str | None = None,
) -> None:
    """Render a reusable information card with optional status pill and color dot."""
    dot_html = (
        f'<span class="ssp-color-dot" style="background-color: {_safe_hex_color(dot_color)};"></span>'
        if dot_color
        else ""
    )
    pill_html = status_pill_html(badge, tone=badge_tone) if badge else ""
    _render_html(
        f"""
        <div class="ssp-card ssp-fade-in">
            <div class="ssp-card-header">
                <h3 class="ssp-card-title">{dot_html}{escape(title)}</h3>
                {pill_html}
            </div>
            <p class="ssp-card-body">{escape(body)}</p>
        </div>
        """
    )


def render_subject_summary_card(subject: Subject) -> None:
    """Render the header and metadata summary for a persisted Subject record."""
    safe_color = _safe_hex_color(subject.color)
    days_left = subject.days_until_exam()
    countdown_label, countdown_tone = format_exam_countdown(days_left)
    countdown_pill = status_pill_html(countdown_label, tone=countdown_tone)

    if subject.total_topics > 0 and subject.completion_percentage is not None:
        topics_summary = (
            f"{subject.completed_topics} / {subject.total_topics} topics "
            f"({subject.completion_percentage:.1f}%)"
        )
    else:
        topics_summary = "No topics added yet"

    _render_html(
        f"""
        <div class="ssp-card ssp-fade-in" style="border-top: 3px solid {safe_color}; margin-bottom: 0.6rem;">
            <div class="ssp-card-header">
                <h3 class="ssp-card-title">
                    <span class="ssp-color-dot" style="background-color: {safe_color};"></span>
                    {escape(subject.name)}
                </h3>
                {countdown_pill}
            </div>
            <div class="ssp-meta-list" style="margin-top: 0.35rem; padding-top: 0.55rem;">
                <span>Exam Date: <strong>{escape(subject.exam_date)}</strong></span>
                <span>Difficulty: <strong>{subject.difficulty} / 5</strong></span>
                <span>Syllabus: <strong>{escape(topics_summary)}</strong></span>
            </div>
        </div>
        """
    )


def render_upcoming_exam_card(subject: Subject) -> None:
    """Render a compact upcoming exam item for the Dashboard."""
    safe_color = _safe_hex_color(subject.color)
    days_left = subject.days_until_exam()
    countdown_label, countdown_tone = format_exam_countdown(days_left)
    countdown_pill = status_pill_html(countdown_label, tone=countdown_tone)

    topics_note = (
        f" · {subject.completed_topics}/{subject.total_topics} topics done"
        if subject.total_topics > 0
        else ""
    )

    _render_html(
        f"""
        <div class="ssp-card ssp-fade-in" style="margin-bottom: 0.65rem; padding: 0.95rem 1.15rem;">
            <div class="ssp-card-header" style="margin-bottom: 0.25rem;">
                <h3 class="ssp-card-title">
                    <span class="ssp-color-dot" style="background-color: {safe_color};"></span>
                    {escape(subject.name)}
                </h3>
                {countdown_pill}
            </div>
            <p class="ssp-card-body">
                Exam: <strong>{escape(subject.exam_date)}</strong> &middot;
                Difficulty: <strong>{subject.difficulty} / 5</strong>{escape(topics_note)}
            </p>
        </div>
        """
    )


def render_subject_preview_card(
    name: str,
    description: str,
    difficulty: str,
    exam_window: str,
    weekly_target: str,
    color: str,
) -> None:
    """Render a preview subject card (retained for component compatibility)."""
    safe_color = _safe_hex_color(color)
    preview_pill = status_pill_html("Preview Layout", tone="warning")
    _render_html(
        f"""
        <div class="ssp-card ssp-fade-in" style="border-top: 3px solid {safe_color};">
            <div class="ssp-card-header">
                <h3 class="ssp-card-title">
                    <span class="ssp-color-dot" style="background-color: {safe_color};"></span>
                    {escape(name)}
                </h3>
                {preview_pill}
            </div>
            <p class="ssp-card-body">{escape(description)}</p>
            <div class="ssp-meta-list">
                <span>Difficulty: <strong>{escape(difficulty)}</strong></span>
                <span>Exam: <strong>{escape(exam_window)}</strong></span>
                <span>Target: <strong>{escape(weekly_target)}</strong></span>
            </div>
        </div>
        """
    )


def render_schedule_allocation_row(
    *,
    subject_name: str,
    subject_color: str,
    planned_minutes: int,
    blocks_summary: str,
    meta_text: str,
    is_revision: bool = False,
) -> None:
    """Render a sanitized allocation row for Schedule and Dashboard views."""
    safe_color = _safe_hex_color(subject_color)
    hours, mins = divmod(planned_minutes, 60)
    duration_label = f"{hours}h {mins:02d}m ({planned_minutes} min)" if hours > 0 else f"{mins} min"
    rev_pill = status_pill_html("Revision Priority 1.5x", tone="warning") if is_revision else ""
    _render_html(
        f"""
        <div class="ssp-schedule-row ssp-fade-in" style="border-left: 4px solid {safe_color};">
            <div class="ssp-schedule-left">
                <span class="ssp-color-dot" style="background-color: {safe_color};"></span>
                <strong>{escape(subject_name)}</strong>
                {rev_pill}
                <span style="color: var(--ssp-text-secondary); font-size: 0.84rem;">{escape(meta_text)}</span>
            </div>
            <div class="ssp-schedule-right">
                <strong>{escape(duration_label)}</strong>
                <span>&middot; {escape(blocks_summary)}</span>
            </div>
        </div>
        """
    )


def render_timeline_slot_row(
    *,
    start_time: str,
    end_time: str,
    title: str,
    duration_minutes: int,
    slot_type: str,
    dot_color: str | None = None,
    badge_text: str | None = None,
) -> None:
    """Render a single chronological focus or break slot row."""
    is_break = slot_type == "break"
    row_cls = "ssp-schedule-row ssp-schedule-row--break" if is_break else "ssp-schedule-row"
    dot_html = (
        f'<span class="ssp-color-dot" style="background-color: {_safe_hex_color(dot_color)};"></span>'
        if dot_color and not is_break
        else ""
    )
    pill = status_pill_html(badge_text, tone="neutral" if is_break else "accent") if badge_text else ""
    _render_html(
        f"""
        <div class="{row_cls}">
            <div class="ssp-schedule-left">
                <span class="ssp-schedule-time">{escape(start_time)} - {escape(end_time)}</span>
                {dot_html}
                <span>{escape(title)}</span>
                {pill}
            </div>
            <div class="ssp-schedule-right">
                <span>{duration_minutes} min</span>
            </div>
        </div>
        """
    )


def render_session_record_row(
    *,
    subject_name: str,
    subject_color: str,
    duration_label: str,
    timestamp_label: str,
    completion_type: str = "completed",
) -> None:
    """Render a sanitized completed study session row for Focus Zone and Dashboard."""
    safe_color = _safe_hex_color(subject_color)
    badge_text = "Completed" if completion_type == "completed" else "Finished Early"
    badge_tone = "success" if completion_type == "completed" else "warning"
    pill = status_pill_html(badge_text, tone=badge_tone)
    _render_html(
        f"""
        <div class="ssp-schedule-row ssp-fade-in" style="border-left: 4px solid {safe_color};">
            <div class="ssp-schedule-left">
                <span class="ssp-color-dot" style="background-color: {safe_color};"></span>
                <strong>{escape(subject_name)}</strong>
                {pill}
            </div>
            <div class="ssp-schedule-right">
                <strong>{escape(duration_label)}</strong>
                <span>&middot; {escape(timestamp_label)}</span>
            </div>
        </div>
        """
    )
