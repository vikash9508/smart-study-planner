"""Dashboard page integrated with Phase 6 analytics, SQLite sessions, and schedules."""

from datetime import date, datetime
import streamlit as st
from components.cards import (
    render_hero_banner,
    render_metric_card,
    render_schedule_allocation_row,
    render_session_record_row,
    render_upcoming_exam_card,
)
from components.charts import render_weekly_activity_chart
from components.empty_state import render_empty_state
from components.layout import (
    APP_TAGLINE,
    APP_TITLE,
    PAGE_ROUTES,
    render_page_header,
    render_section_header,
)
from components.timer_state import format_duration_hms
from planner.database import (
    compute_allocation_fingerprint,
    compute_preview_fingerprint,
    count_subjects,
    get_active_db_path,
    get_plan_entries_by_date,
    get_plan_entries_in_range,
    get_recent_sessions,
    get_schedule_consistency_status,
    get_settings,
    get_today_study_summary,
    get_upcoming_exams,
    get_weekly_study_hours,
    init_db,
    list_study_sessions,
    list_subjects,
    save_schedule,
)
from planner.models import PlannerError
from planner.progress import DateRangePreset, compute_progress_report
from planner.replanner import compute_historical_deficits
from planner.scheduler import convert_minutes_to_focus_blocks, generate_schedule


def _format_minutes(minutes: int) -> str:
    hours, mins = divmod(minutes, 60)
    return f"{hours}h {mins:02d}m" if hours > 0 else f"{mins} min"


def _format_session_ts(iso_str: str) -> str:
    try:
        return datetime.fromisoformat(iso_str).strftime("%b %d · %H:%M")
    except ValueError:
        return iso_str


def render() -> None:
    """Render the Dashboard page with consistent analytics, schedule, and exam views."""
    db_path = get_active_db_path()
    today = date.today()
    today_iso = today.isoformat()

    try:
        init_db(db_path)
        subjects = list_subjects(db_path=db_path)
        total_subjects = count_subjects(db_path=db_path)
        upcoming_exams = get_upcoming_exams(limit=4, db_path=db_path)
        user_settings = get_settings(db_path=db_path)
        today_entries = get_plan_entries_by_date(today_iso, db_path=db_path)
        all_sessions = list_study_sessions(db_path=db_path)
        all_plans = get_plan_entries_in_range("1900-01-01", "2999-12-31", db_path=db_path)
        consistency = get_schedule_consistency_status(reference_date=today, db_path=db_path)
        today_summary = get_today_study_summary(reference_date=today, db_path=db_path)
        week_labels, week_hours = get_weekly_study_hours(reference_date=today, db_path=db_path)
        recent_sessions = get_recent_sessions(limit=5, db_path=db_path)
        analytics_report = compute_progress_report(
            subjects,
            all_sessions,
            all_plans,
            user_settings,
            preset=DateRangePreset.ALL_TIME,
            reference_date=today,
        )
        _, _, deficit_summaries = compute_historical_deficits(
            subjects,
            all_plans,
            all_sessions,
            reference_date=today,
        )
    except PlannerError as exc:
        st.error(f"Could not load dashboard data: {exc}")
        return

    subject_map = {s.id: s for s in subjects if s.id is not None}
    today_label = today.strftime("%A, %B %d, %Y")
    is_today_rest_day = today.strftime("%A") in user_settings.weekly_days_off

    render_page_header(
        title="Welcome back",
        subtitle=f"Today is {today_label}",
        badge="Workspace Ready",
        badge_tone="accent",
    )

    flash_msg = st.session_state.pop("dashboard_flash_success", None)
    if flash_msg:
        st.success(flash_msg)
    flash_warn = st.session_state.pop("dashboard_flash_warning", None)
    if flash_warn:
        st.warning(flash_warn)

    hero_col, cta_col = st.columns([2.0, 1.15], gap="medium", vertical_alignment="center")
    with hero_col:
        render_hero_banner(
            title=APP_TITLE,
            tagline=APP_TAGLINE,
            description=(
                "Organize your subjects by difficulty and exam urgency, focus in "
                "structured Pomodoro intervals, and track your study consistency in "
                "one calm workspace."
            ),
            badge="Study Overview",
        )
    with cta_col:
        st.markdown("##### Ready to focus?")
        st.caption("Jump directly into Focus Zone or view detailed analytics.")
        if st.button(
            "Start Focus",
            type="primary",
            icon=":material/play_arrow:",
            width="stretch",
            key="dashboard_start_focus",
        ):
            st.switch_page(PAGE_ROUTES["focus_zone"])
        if st.button(
            "View Detailed Analytics",
            icon=":material/insights:",
            width="stretch",
            key="dashboard_view_analytics",
        ):
            st.switch_page(PAGE_ROUTES["progress"])

    subject_hint = (
        f"{len(upcoming_exams)} upcoming exam(s)"
        if total_subjects > 0
        else "No subjects added yet"
    )
    total_hours_val = analytics_report.lifetime_total_seconds / 3600.0
    today_time_label = format_duration_hms(today_summary.total_seconds)
    study_streak = analytics_report.streaks.current_streak
    streak_label = f"{study_streak} day" if study_streak == 1 else f"{study_streak} days"

    m1, m2, m3, m4 = st.columns(4, gap="small")
    with m1:
        render_metric_card("Total Subjects", str(total_subjects), subject_hint)
    with m2:
        render_metric_card(
            "Total Study Hours",
            f"{total_hours_val:.1f} hrs",
            f"Today: {today_time_label} ({today_summary.session_count} completed)",
        )
    with m3:
        render_metric_card(
            "Current Study Streak",
            streak_label,
            f"Best: {analytics_report.streaks.longest_streak} day(s)"
            if study_streak > 0
            else "Complete a focus session to start",
        )
    with m4:
        render_metric_card(
            "Daily Goal Completion",
            f"{today_summary.goal_percentage:.0f}%",
            f"{today_time_label} / {user_settings.formatted_daily_availability} target",
        )

    st.progress(
        today_summary.capped_progress,
        text=(
            f"Today's Focused Progress: {today_time_label} of "
            f"{user_settings.formatted_daily_availability} ({today_summary.goal_percentage:.1f}%)"
        ),
    )

    st.write("")

    # Today's study schedule & Upcoming examinations
    left_col, right_col = st.columns(2, gap="large")
    with left_col:
        render_section_header(
            "Today's Study Schedule",
            "Planned study blocks generated for today (planned time is not logged completion).",
        )
        if consistency.is_stale:
            st.warning(
                "Your subjects or availability changed since this schedule was generated. "
                "Open Schedule to review or regenerate."
            )
        meaningful_deficits = [d for d in deficit_summaries if d.missed_minutes >= 10]
        if meaningful_deficits:
            top_deficit = max(meaningful_deficits, key=lambda d: d.missed_minutes)
            total_deficit_min = sum(d.missed_minutes for d in meaningful_deficits)
            st.info(
                f"Adaptive insight: {len(meaningful_deficits)} subject(s) show "
                f"{total_deficit_min} min of uncompleted planned time over the last 7 days "
                f"(highest: {top_deficit.subject_name} at {top_deficit.missed_minutes} min)."
            )
            if st.button(
                "Review Adaptive Replan",
                icon=":material/tune:",
                width="stretch",
                key="dashboard_review_replan_btn",
            ):
                st.session_state["schedule_open_replan"] = True
                st.switch_page(PAGE_ROUTES["schedule"])

        if today_entries:
            total_today_mins = sum(e.planned_minutes for e in today_entries)
            total_today_blocks = sum(
                convert_minutes_to_focus_blocks(
                    e.planned_minutes, user_settings.focus_duration
                ).total_blocks
                for e in today_entries
            )
            t1, t2 = st.columns(2, gap="small")
            with t1:
                render_metric_card(
                    "Planned Today",
                    _format_minutes(total_today_mins),
                    f"{len(today_entries)} subject(s) scheduled",
                )
            with t2:
                render_metric_card(
                    "Scheduled Blocks",
                    str(total_today_blocks),
                    f"{user_settings.focus_duration} min focus target",
                )
            st.write("")
            for entry in today_entries:
                subj = subject_map.get(entry.subject_id)
                if subj is None:
                    continue
                days_left = (date.fromisoformat(subj.exam_date) - today).days
                is_rev = days_left == 1
                bd = convert_minutes_to_focus_blocks(
                    entry.planned_minutes, user_settings.focus_duration
                )
                blocks_label = (
                    f"{bd.total_blocks} block(s)"
                    if bd.partial_block_minutes == 0
                    else f"{bd.full_blocks} full + {bd.partial_block_minutes}m"
                )
                render_schedule_allocation_row(
                    subject_name=subj.name,
                    subject_color=subj.color,
                    planned_minutes=entry.planned_minutes,
                    blocks_summary=blocks_label,
                    meta_text=f"Diff {subj.difficulty}/5 · {days_left}d left",
                    is_revision=is_rev,
                )
            if st.button(
                "Open Complete Schedule",
                icon=":material/calendar_month:",
                width="stretch",
                key="dashboard_open_schedule_btn",
            ):
                st.switch_page(PAGE_ROUTES["schedule"])
        elif is_today_rest_day:
            render_empty_state(
                title="Today is a scheduled rest day",
                description=(
                    f"{today.strftime('%A')} is configured in your weekly days off, so no "
                    "study sessions are scheduled today."
                ),
                icon_key="calendar",
                hint="Open Schedule to view upcoming study days",
            )
            if st.button(
                "Open Schedule",
                icon=":material/calendar_month:",
                width="stretch",
                key="dashboard_rest_open_schedule",
            ):
                st.switch_page(PAGE_ROUTES["schedule"])
        else:
            render_empty_state(
                title="No study plan scheduled for today",
                description=(
                    "Generate a weighted study plan from your subjects and exam dates "
                    "to see today's recommended study blocks here."
                ),
                icon_key="calendar",
                hint="Add subjects first, then generate your plan",
            )
            btn_gen, btn_open = st.columns(2, gap="small")
            with btn_gen:
                if st.button(
                    "Generate Study Plan",
                    type="primary",
                    icon=":material/auto_awesome:",
                    width="stretch",
                    key="dashboard_generate_plan_btn",
                ):
                    if not subjects:
                        st.session_state["dashboard_flash_warning"] = (
                            "Add at least one subject with an upcoming exam before generating a plan."
                        )
                        st.rerun()
                    result = generate_schedule(subjects, user_settings, start_date=today)
                    if result.entries:
                        save_schedule(
                            result.entries,
                            start_date=result.start_date,
                            replace_future=True,
                            allocation_fingerprint=compute_allocation_fingerprint(
                                subjects, user_settings
                            ),
                            preview_fingerprint=compute_preview_fingerprint(user_settings),
                            db_path=db_path,
                        )
                        st.session_state["dashboard_flash_success"] = (
                            f"Generated study plan ({len(result.entries)} study blocks)."
                        )
                    else:
                        st.session_state["dashboard_flash_warning"] = (
                            result.message or "No eligible study blocks to generate."
                        )
                    st.rerun()
            with btn_open:
                if st.button(
                    "Open Complete Schedule",
                    icon=":material/calendar_month:",
                    width="stretch",
                    key="dashboard_empty_open_schedule",
                ):
                    st.switch_page(PAGE_ROUTES["schedule"])

    with right_col:
        render_section_header(
            "Upcoming Examinations",
            "Nearest deadlines weighted by days remaining and difficulty.",
        )
        if upcoming_exams:
            for exam_subject in upcoming_exams:
                render_upcoming_exam_card(exam_subject)
        elif total_subjects > 0:
            render_empty_state(
                title="No upcoming examinations",
                description=(
                    "All recorded subjects have examination dates in the past. "
                    "Add a new subject or update an exam date in Subjects."
                ),
                icon_key="flag",
            )
        else:
            render_empty_state(
                title="No examinations recorded",
                description=(
                    "Add subjects with examination dates in the Subjects workspace "
                    "to track countdowns and difficulty weights here."
                ),
                icon_key="flag",
                hint="Go to Subjects to add your first course",
            )

    st.write("")

    # Weekly activity chart & Quick actions
    chart_col, actions_col = st.columns([2.2, 1.0], gap="large")
    with chart_col:
        render_section_header(
            "Weekly Activity",
            "Actual logged focus hours across the current week (Monday - Sunday).",
        )
        render_weekly_activity_chart(
            days=week_labels,
            hours=week_hours,
            height=250,
            key="dashboard_weekly_chart",
        )

    with actions_col:
        render_section_header(
            "Quick Actions",
            "Navigate directly to any workspace.",
        )
        if st.button(
            "Manage Subjects",
            icon=":material/menu_book:",
            width="stretch",
            key="qa_subjects",
        ):
            st.switch_page(PAGE_ROUTES["subjects"])
        if st.button(
            "Open Schedule",
            icon=":material/calendar_month:",
            width="stretch",
            key="qa_schedule",
        ):
            st.switch_page(PAGE_ROUTES["schedule"])
        if st.button(
            "View Progress",
            icon=":material/insights:",
            width="stretch",
            key="qa_progress",
        ):
            st.switch_page(PAGE_ROUTES["progress"])
        if st.button(
            "Preferences & Settings",
            icon=":material/settings:",
            width="stretch",
            key="qa_settings",
        ):
            st.switch_page(PAGE_ROUTES["settings"])

    st.write("")
    render_section_header(
        "Recent Study Activity",
        "Latest completed and early-finished focus sessions.",
    )
    if recent_sessions:
        for rec in recent_sessions:
            render_session_record_row(
                subject_name=rec.subject_name,
                subject_color=rec.subject_color,
                duration_label=format_duration_hms(rec.session.effective_seconds),
                timestamp_label=_format_session_ts(rec.session.start_time),
                completion_type=rec.session.completion_type,
            )
    else:
        render_empty_state(
            title="No study sessions logged yet",
            description=(
                "Start a focus session in Focus Zone to begin tracking your daily "
                "study hours, goal completion, and streak."
            ),
            icon_key="clock",
        )


render()
