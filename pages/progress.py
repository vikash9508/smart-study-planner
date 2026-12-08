"""Advanced Progress Analytics, Visualizations, Consistency Heatmap, and Session History."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import streamlit as st
from components.cards import (
    format_exam_countdown,
    render_info_card,
    render_metric_card,
    render_session_record_row,
)
from components.charts import (
    render_planned_vs_actual_chart,
    render_study_activity_chart,
    render_study_heatmap,
    render_study_trend_chart,
    render_subject_distribution_chart,
    render_subject_performance_chart,
)
from components.empty_state import render_empty_state
from components.layout import (
    PAGE_ROUTES,
    render_html_block,
    render_page_header,
    render_section_header,
)
from planner.database import (
    get_active_db_path,
    get_plan_entries_in_range,
    get_settings,
    init_db,
    list_study_sessions,
    list_subjects,
)
from planner.exporter import export_sessions_csv, export_subject_performance_csv
from planner.models import PlannerError, Subject
from planner.progress import (
    DateRangePreset,
    build_study_heatmap_grid,
    build_subject_performance_dataframe,
    compute_progress_report,
    filter_and_paginate_sessions,
    format_duration_compact,
)


def _reset_progress_filters() -> None:
    today = date.today()
    st.session_state["progress_preset_pending"] = DateRangePreset.LAST_30_DAYS.value
    st.session_state["progress_subject_pending"] = None
    st.session_state["progress_custom_start"] = today - timedelta(days=29)
    st.session_state["progress_custom_end"] = today
    st.session_state["history_completion_pending"] = "all"
    st.session_state["history_sort_pending"] = "newest"
    st.session_state["history_search_pending"] = ""
    st.session_state["history_page"] = 1


def _format_session_timestamp(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%Y-%m-%d · %H:%M")
    except ValueError:
        return iso_str


def render() -> None:
    """Render the Phase 6 Progress Analytics workspace."""
    db_path = get_active_db_path()
    today = date.today()

    try:
        init_db(db_path)
        subjects = list_subjects(db_path=db_path)
        sessions = list_study_sessions(db_path=db_path)
        plan_entries = get_plan_entries_in_range("1900-01-01", "2999-12-31", db_path=db_path)
        user_settings = get_settings(db_path=db_path)
    except PlannerError as exc:
        st.error(f"Could not load progress analytics: {exc}")
        return

    subject_map: dict[int, Subject] = {
        s.id: s for s in subjects if s.id is not None
    }

    # Apply any pending resets cleanly before instantiating filter widgets
    for pending_key, target_key in (
        ("progress_preset_pending", "progress_date_preset"),
        ("progress_subject_pending", "progress_subject_filter"),
        ("history_completion_pending", "history_completion_filter"),
        ("history_sort_pending", "history_sort_order"),
        ("history_search_pending", "history_search_query"),
    ):
        if pending_key in st.session_state:
            st.session_state[target_key] = st.session_state.pop(pending_key)

    render_page_header(
        title="Progress & Analytics",
        subtitle=(
            "Analyze focused study hours, plan adherence, goal consistency, "
            "live syllabus progress, and complete session history."
        ),
        badge="Live Analytics",
        badge_tone="accent",
    )

    # Filter Bar
    preset_options = [p.value for p in DateRangePreset]
    f_range, f_subj, f_reset = st.columns([1.3, 1.3, 1.0], gap="small", vertical_alignment="bottom")
    with f_range:
        selected_preset = st.selectbox(
            "Date Range",
            options=preset_options,
            index=preset_options.index(DateRangePreset.LAST_30_DAYS.value),
            key="progress_date_preset",
        )
    with f_subj:
        subject_options: list[int | None] = [None] + list(subject_map.keys())
        selected_subject_id = st.selectbox(
            "Subject Filter",
            options=subject_options,
            format_func=lambda sid: (
                "All Subjects" if sid is None else subject_map[sid].name
            ),
            key="progress_subject_filter",
        )
    with f_reset:
        if st.button(
            "Reset Filters",
            icon=":material/filter_alt_off:",
            width="stretch",
            key="progress_reset_filters_btn",
        ):
            _reset_progress_filters()
            st.rerun()

    custom_start = None
    custom_end = None
    if selected_preset == DateRangePreset.CUSTOM.value:
        c_start_col, c_end_col = st.columns(2, gap="small")
        with c_start_col:
            custom_start = st.date_input(
                "Start Date",
                value=st.session_state.get("progress_custom_start", today - timedelta(days=13)),
                key="progress_custom_start",
            )
        with c_end_col:
            custom_end = st.date_input(
                "End Date",
                value=st.session_state.get("progress_custom_end", today),
                key="progress_custom_end",
            )

    try:
        report = compute_progress_report(
            subjects,
            sessions,
            plan_entries,
            user_settings,
            preset=selected_preset,
            custom_start=custom_start,
            custom_end=custom_end,
            subject_id_filter=selected_subject_id,
            reference_date=today,
        )
    except PlannerError as exc:
        st.error(str(exc))
        return

    window = report.date_window
    range_caption = (
        f"Showing **{window.preset}** ({window.start_date.isoformat()} to "
        f"{window.end_date.isoformat()}). Historical adherence and goal metrics exclude "
        "future dates."
    )
    if window.includes_today:
        range_caption += " Today's metrics are **in progress**."
    st.caption(range_caption)

    # -----------------------------------------------------------------------
    # Overview Metrics: Selected Period vs Lifetime
    # -----------------------------------------------------------------------
    render_section_header(
        "Overview Metrics",
        "Top row reflects the selected date range; bottom row tracks lifetime consistency.",
    )
    p1, p2, p3, p4 = st.columns(4, gap="small")
    with p1:
        st.caption("Selected Period")
        render_metric_card(
            "Total Study Hours",
            f"{report.total_actual_seconds / 3600.0:.1f} hrs",
            f"{format_duration_compact(report.total_actual_seconds)} focused",
        )
    with p2:
        st.caption("Selected Period")
        render_metric_card(
            "Logged Focus Sessions",
            str(report.total_sessions),
            (
                f"{report.completed_sessions} completed · "
                f"{report.early_finished_sessions} finished early"
            ),
        )
    with p3:
        st.caption("Selected Period (Historical)")
        planned_hrs = report.total_planned_seconds / 3600.0
        upcoming_note = (
            f" (+{report.upcoming_planned_seconds / 3600.0:.1f}h upcoming)"
            if report.upcoming_planned_seconds > 0
            else "Historical planned target"
        )
        render_metric_card(
            "Planned Study Hours",
            f"{planned_hrs:.1f} hrs",
            upcoming_note.strip(),
        )
    with p4:
        st.caption("Selected Period")
        adh_val = (
            f"{report.adherence_pct:.1f}%"
            if report.adherence_pct is not None
            else "Not Applicable"
        )
        adh_hint = (
            "Actual / historical planned"
            if report.adherence_pct is not None
            else "No historical plan in range"
        )
        render_metric_card("Plan Adherence", adh_val, adh_hint)

    st.write("")
    l1, l2, l3, l4 = st.columns(4, gap="small")
    with l1:
        st.caption("Selected Period")
        render_metric_card(
            "Average Daily Study",
            format_duration_compact(report.goal_analytics.average_daily_seconds),
            (
                f"Avg session: {format_duration_compact(report.average_session_seconds)}"
                if report.total_sessions > 0
                else "No sessions in period"
            ),
        )
    with l2:
        st.caption("Selected Period (Current Goal)")
        ga = report.goal_analytics
        goal_val = (
            f"{ga.goal_success_rate:.1f}%"
            if ga.goal_success_rate is not None
            else "Not Applicable"
        )
        goal_hint = (
            f"{ga.achieved_days}/{ga.eligible_days_count} eligible day(s)"
            if ga.eligible_days_count > 0
            else "No completed eligible days yet"
        )
        render_metric_card("Goal Success Rate", goal_val, goal_hint)
    with l3:
        st.caption("Lifetime Metric")
        cur_s = report.streaks.current_streak
        render_metric_card(
            "Current Streak",
            f"{cur_s} day" if cur_s == 1 else f"{cur_s} days",
            f"Studied days: {report.streaks.distinct_studied_days}",
        )
    with l4:
        st.caption("Lifetime Metric")
        long_s = report.streaks.longest_streak
        render_metric_card(
            "Longest Streak",
            f"{long_s} day" if long_s == 1 else f"{long_s} days",
            (
                f"Lifetime: {report.lifetime_total_seconds / 3600.0:.1f} hrs "
                f"({report.lifetime_total_sessions} sessions)"
            ),
        )

    st.caption(report.goal_analytics.disclosure)

    # -----------------------------------------------------------------------
    # Rule-Based Study Insights
    # -----------------------------------------------------------------------
    st.write("")
    render_section_header(
        "Study Insights",
        "Deterministic observations computed directly from your logged study records.",
    )
    with st.container(border=True):
        for insight in report.insights:
            st.markdown(f"- {insight}")

    # -----------------------------------------------------------------------
    # Study Activity & Planned vs Actual Charts
    # -----------------------------------------------------------------------
    st.write("")
    render_section_header(
        f"Study Activity ({report.activity_granularity})",
        (
            "Historical planned comparisons use currently stored plan entries and may "
            "reflect edits or deletions to plans and subjects."
        ),
    )

    if not report.period_comparisons:
        render_empty_state(
            title="No historical study span in selected range",
            description=(
                "The chosen custom date range lies entirely in the future. Future "
                "dates are excluded from historical study activity and missed-goal totals."
            ),
            icon_key="calendar",
        )
    else:
        p_labels = [p.label for p in report.period_comparisons]
        p_actual = [round(p.actual_seconds / 3600.0, 2) for p in report.period_comparisons]
        p_planned = [round(p.planned_seconds / 3600.0, 2) for p in report.period_comparisons]

        act_tab, pva_tab, trend_tab = st.tabs(
            ["Activity Over Time", "Planned vs. Actual", "Study Trend"]
        )
        with act_tab:
            render_study_activity_chart(
                p_labels,
                p_actual,
                granularity=report.activity_granularity,
                height=270,
                key="progress_activity_chart",
            )
        with pva_tab:
            render_planned_vs_actual_chart(
                p_labels,
                p_planned,
                p_actual,
                height=270,
                key="progress_pva_chart",
            )
        with trend_tab:
            render_study_trend_chart(
                p_labels,
                p_actual,
                height=270,
                key="progress_trend_chart",
            )

    # -----------------------------------------------------------------------
    # Subject Performance & Distribution
    # -----------------------------------------------------------------------
    st.write("")
    render_section_header(
        "Subject Performance",
        "Focused study time, distribution share, adherence, and remaining planned deficits.",
    )
    if not subjects:
        render_empty_state(
            title="No subjects recorded yet",
            description="Add subjects in the Subjects workspace to view subject-level analytics.",
            icon_key="book",
        )
        if st.button("Go to Subjects", icon=":material/menu_book:", key="progress_go_subjects"):
            st.switch_page(PAGE_ROUTES["subjects"])
    else:
        sub_left, sub_right = st.columns([1.35, 1.0], gap="large")
        s_names = [r.name for r in report.subject_rows]
        s_actual = [round(r.actual_seconds / 3600.0, 2) for r in report.subject_rows]
        s_planned = [round(r.planned_seconds / 3600.0, 2) for r in report.subject_rows]
        s_colors = [r.color for r in report.subject_rows]

        with sub_left:
            st.caption("Planned vs. Actual Hours by Subject")
            render_subject_performance_chart(
                s_names,
                s_planned,
                s_actual,
                height=285,
                key="progress_subject_pva_chart",
            )
        with sub_right:
            st.caption("Focused Study Share")
            render_subject_distribution_chart(
                s_names,
                s_actual,
                s_colors,
                height=285,
                key="progress_subject_donut_chart",
            )

        perf_df = build_subject_performance_dataframe(report.subject_rows)
        st.dataframe(
            perf_df,
            width="stretch",
            hide_index=True,
        )
        if report.subject_rows:
            perf_csv_bytes = export_subject_performance_csv(report.subject_rows)
            st.download_button(
                label=f"Download Subject Performance CSV ({len(report.subject_rows)} subjects)",
                data=perf_csv_bytes,
                file_name=f"subject-performance-{today.isoformat()}.csv",
                mime="text/csv",
                icon=":material/table_view:",
                key="progress_export_subject_perf_csv",
            )

    # -----------------------------------------------------------------------
    # Syllabus Progress (Live Snapshot)
    # -----------------------------------------------------------------------
    st.write("")
    render_section_header(
        "Syllabus Progress (Live Snapshot)",
        (
            "Reflects current topic completion across your subject library "
            "(not filtered by historical dates; syllabus completion alone does not predict exam outcomes)."
        ),
    )
    if subjects:
        if report.overall_total_topics > 0 and report.overall_syllabus_pct is not None:
            st.progress(
                report.overall_completed_topics / report.overall_total_topics,
                text=(
                    f"Overall Syllabus Completion: {report.overall_completed_topics} / "
                    f"{report.overall_total_topics} topics ({report.overall_syllabus_pct:.1f}%)"
                ),
            )
        else:
            st.caption("No syllabus topics added across your subjects yet.")

        for idx in range(0, len(report.subject_rows), 2):
            cols = st.columns(2, gap="medium")
            for col, row in zip(cols, report.subject_rows[idx : idx + 2]):
                with col:
                    with st.container(border=True):
                        countdown_lbl, countdown_tone = format_exam_countdown(
                            row.days_until_exam
                        )
                        syllabus_txt = (
                            f"{row.completed_topics}/{row.total_topics} topics ({row.syllabus_pct:.1f}%)"
                            if row.total_topics > 0 and row.syllabus_pct is not None
                            else "No topics recorded"
                        )
                        render_info_card(
                            title=row.name,
                            body=f"Exam: {row.exam_date} · {syllabus_txt}",
                            badge=countdown_lbl,
                            badge_tone=countdown_tone,
                            dot_color=row.color,
                        )
                        if row.total_topics > 0:
                            st.progress(row.completed_topics / row.total_topics)
                        else:
                            st.caption("No topics added for this subject.")
    else:
        render_empty_state(
            title="No syllabus progress to display",
            description="Create subjects and topics in Subjects to track syllabus completion.",
            icon_key="book",
        )

    # -----------------------------------------------------------------------
    # Study Consistency & Heatmap (Lifetime)
    # -----------------------------------------------------------------------
    st.write("")
    hm_head_col, hm_ctrl_col = st.columns([2.1, 1.2], gap="small", vertical_alignment="bottom")
    with hm_head_col:
        render_section_header(
            "Study Consistency Heatmap (Lifetime)",
            report.streaks.disclosure,
        )
    with hm_ctrl_col:
        heatmap_weeks = st.selectbox(
            "Heatmap Window",
            options=[12, 26, 52],
            index=0,
            format_func=lambda w: f"Previous {w} weeks" if w < 52 else "Previous 52 weeks (1 year)",
            key="progress_heatmap_weeks",
        )

    heatmap_cells = build_study_heatmap_grid(
        sessions,
        user_settings,
        weeks=int(heatmap_weeks),
        reference_date=today,
    )
    render_study_heatmap(heatmap_cells, height=235, key="progress_consistency_heatmap")

    c1, c2, c3, c4 = st.columns(4, gap="medium")
    with c1:
        render_metric_card("Current Streak", f"{report.streaks.current_streak}d", "Active streak")
    with c2:
        render_metric_card("Longest Streak", f"{report.streaks.longest_streak}d", "Best historical run")
    with c3:
        render_metric_card(
            "Studied Days",
            str(report.streaks.distinct_studied_days),
            f"Last studied: {report.streaks.last_study_date or 'Never'}",
        )
    with c4:
        render_metric_card(
            "This Week Consistency",
            f"{report.streaks.weekly_consistency_pct:.0f}%",
            "Active vs. eligible weekdays",
        )

    # -----------------------------------------------------------------------
    # Session History (Filtered & Paginated)
    # -----------------------------------------------------------------------
    st.write("")
    render_section_header(
        "Session History",
        (
            "Complete focus session log. Cross-midnight sessions remain a single history "
            "entry while their focused seconds split across local calendar dates in charts."
        ),
    )

    h1, h2 = st.columns([1.5, 1.0], gap="small")
    with h1:
        history_search = st.text_input(
            "Search by subject",
            placeholder="Filter subject name...",
            key="history_search_query",
        )
    with h2:
        completion_filter = st.selectbox(
            "Completion Type",
            options=["all", "completed", "finished_early"],
            format_func=lambda v: {
                "all": "All Completions",
                "completed": "Completed",
                "finished_early": "Finished Early",
            }[v],
            key="history_completion_filter",
        )

    h3, h4 = st.columns([1.0, 1.2], gap="small", vertical_alignment="bottom")
    with h3:
        sort_order = st.selectbox(
            "Sort Order",
            options=["newest", "oldest"],
            format_func=lambda v: "Newest First" if v == "newest" else "Oldest First",
            key="history_sort_order",
        )

    page_num = int(st.session_state.get("history_page", 1))
    all_matching_history = filter_and_paginate_sessions(
        sessions,
        subject_map,
        start_date=window.start_date if selected_preset != DateRangePreset.ALL_TIME.value else None,
        end_date=window.end_date if selected_preset != DateRangePreset.ALL_TIME.value else None,
        subject_id=selected_subject_id,
        completion_type=completion_filter,
        search_query=history_search,
        sort_order=sort_order,
        page=1,
        page_size=max(1, len(sessions)),
    )
    with h4:
        if all_matching_history.total_count > 0:
            history_csv_bytes = export_sessions_csv(
                [rec.session for rec in all_matching_history.items],
                subjects,
            )
            st.download_button(
                label=f"Export CSV ({all_matching_history.total_count})",
                data=history_csv_bytes,
                file_name=f"session-history-{today.isoformat()}.csv",
                mime="text/csv",
                icon=":material/download:",
                width="stretch",
                key="progress_export_sessions_csv",
                help="Exports all matching filtered sessions across every page.",
            )
        else:
            st.button(
                "Export CSV (0)",
                icon=":material/download:",
                disabled=True,
                width="stretch",
                key="progress_export_sessions_csv_empty",
            )

    history_page = filter_and_paginate_sessions(
        sessions,
        subject_map,
        start_date=window.start_date if selected_preset != DateRangePreset.ALL_TIME.value else None,
        end_date=window.end_date if selected_preset != DateRangePreset.ALL_TIME.value else None,
        subject_id=selected_subject_id,
        completion_type=completion_filter,
        search_query=history_search,
        sort_order=sort_order,
        page=page_num,
        page_size=8,
    )
    st.session_state["history_page"] = history_page.page

    if history_page.total_count == 0:
        render_empty_state(
            title="No matching study sessions",
            description=(
                "No logged focus sessions match the active date range and filters."
            ),
            icon_key="clock",
        )
    else:
        st.caption(
            f"Showing {len(history_page.items)} of {history_page.total_count} matching session(s) "
            f"(Page {history_page.page} of {history_page.total_pages})."
        )
        for rec in history_page.items:
            sess = rec.session
            planned_txt = (
                f" · Planned block: {round(sess.planned_duration_seconds / 60)}m"
                if sess.planned_duration_seconds
                else ""
            )
            plan_date_txt = (
                f" · Plan date: {sess.planned_date}" if sess.planned_date else ""
            )
            ts_lbl = f"{_format_session_timestamp(sess.start_time)}{planned_txt}{plan_date_txt}"
            render_session_record_row(
                subject_name=rec.subject_name,
                subject_color=rec.subject_color,
                duration_label=format_duration_compact(sess.effective_seconds),
                timestamp_label=ts_lbl,
                completion_type=sess.completion_type,
            )

        if history_page.total_pages > 1:
            pg_prev, pg_info, pg_next = st.columns([1.0, 1.5, 1.0], vertical_alignment="center")
            with pg_prev:
                if st.button(
                    "Previous",
                    icon=":material/chevron_left:",
                    disabled=history_page.page <= 1,
                    width="stretch",
                    key="history_prev_btn",
                ):
                    st.session_state["history_page"] = history_page.page - 1
                    st.rerun()
            with pg_info:
                render_html_block(
                    f"<div style='text-align:center; color:var(--ssp-text-secondary);'>Page {history_page.page} of {history_page.total_pages}</div>"
                )
            with pg_next:
                if st.button(
                    "Next",
                    icon=":material/chevron_right:",
                    disabled=history_page.page >= history_page.total_pages,
                    width="stretch",
                    key="history_next_btn",
                ):
                    st.session_state["history_page"] = history_page.page + 1
                    st.rerun()


render()
