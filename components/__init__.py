"""Reusable Streamlit UI components package for Smart Study Planner."""

from components.cards import (
    format_exam_countdown,
    render_hero_banner,
    render_info_card,
    render_metric_card,
    render_schedule_allocation_row,
    render_session_record_row,
    render_subject_preview_card,
    render_subject_summary_card,
    render_timeline_slot_row,
    render_upcoming_exam_card,
)
from components.charts import (
    render_planned_vs_actual_chart,
    render_pomodoro_ring,
    render_study_activity_chart,
    render_study_heatmap,
    render_study_trend_chart,
    render_subject_distribution_chart,
    render_subject_performance_chart,
    render_weekly_activity_chart,
)
from components.empty_state import render_empty_state
from components.layout import (
    APP_TAGLINE,
    APP_TITLE,
    PAGE_ROUTES,
    load_styles,
    render_page_header,
    render_section_header,
    status_pill_html,
)
from components.sidebar import (
    render_sidebar_branding,
    render_sidebar_footer,
    render_sidebar_timer_status,
)
from components.timer_state import (
    format_duration_hms,
    get_or_init_timer,
    persist_pending_session,
    reconcile_timer_state,
)

__all__ = [
    "APP_TAGLINE",
    "APP_TITLE",
    "PAGE_ROUTES",
    "format_duration_hms",
    "format_exam_countdown",
    "get_or_init_timer",
    "load_styles",
    "persist_pending_session",
    "reconcile_timer_state",
    "render_empty_state",
    "render_hero_banner",
    "render_info_card",
    "render_metric_card",
    "render_page_header",
    "render_planned_vs_actual_chart",
    "render_pomodoro_ring",
    "render_schedule_allocation_row",
    "render_section_header",
    "render_session_record_row",
    "render_sidebar_branding",
    "render_sidebar_footer",
    "render_sidebar_timer_status",
    "render_study_activity_chart",
    "render_study_heatmap",
    "render_study_trend_chart",
    "render_subject_distribution_chart",
    "render_subject_performance_chart",
    "render_subject_preview_card",
    "render_subject_summary_card",
    "render_timeline_slot_row",
    "render_upcoming_exam_card",
    "render_weekly_activity_chart",
    "status_pill_html",
]
