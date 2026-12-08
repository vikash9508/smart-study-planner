"""Persistent user settings page backed by SQLite."""

from __future__ import annotations

from datetime import date, time
import streamlit as st
from components.cards import render_info_card
from components.layout import (
    get_active_theme_mode,
    get_theme_tokens,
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
    list_topics,
    reset_settings,
    save_settings,
)
from planner.exporter import (
    export_schedule_csv,
    export_schedule_to_ics,
    export_sessions_csv,
    export_subject_performance_csv,
    export_subjects_and_topics_csv,
)
from planner.models import WEEKDAY_NAMES, PlannerError, Topic, UserSettings
from planner.progress import (
    DateRangePreset,
    compute_progress_report,
    split_session_seconds_by_local_date,
)

_SETTINGS_WIDGET_KEYS = (
    "settings_avail_hours",
    "settings_avail_mins",
    "settings_days_off",
    "settings_pomo_focus",
    "settings_pomo_short",
    "settings_pomo_long",
    "settings_pomo_cycles",
    "settings_start_time",
)


def _clear_settings_widget_state() -> None:
    for key in _SETTINGS_WIDGET_KEYS:
        st.session_state.pop(key, None)


def render() -> None:
    """Render the persistent Settings page."""
    db_path = get_active_db_path()
    try:
        init_db(db_path)
        current = get_settings(db_path=db_path)
    except PlannerError as exc:
        st.error(f"Could not load settings from local database: {exc}")
        return

    render_page_header(
        title="Settings",
        subtitle=(
            "Configure your daily study availability, weekly rest days, and Pomodoro "
            "session preferences. Changes persist locally in SQLite."
        ),
        badge="SQLite Persisted",
        badge_tone="success",
    )

    flash_msg = st.session_state.pop("settings_flash_success", None)
    if flash_msg:
        st.success(flash_msg)

    form_ver = int(st.session_state.get("settings_form_version", 0))
    start_h, start_m = (int(part) for part in current.preferred_start_time.split(":"))

    with st.form(f"user_settings_form_{form_ver}"):
        col_left, col_right = st.columns(2, gap="large")

        with col_left:
            render_section_header(
                "Study Availability",
                "Daily study capacity and recurring days off.",
            )
            av_h_col, av_m_col = st.columns(2, gap="small")
            with av_h_col:
                avail_hours = st.number_input(
                    "Daily Hours",
                    min_value=0,
                    max_value=16,
                    value=current.daily_hours_part,
                    step=1,
                    key=f"settings_avail_hours_{form_ver}",
                )
            with av_m_col:
                avail_mins = st.number_input(
                    "Daily Minutes",
                    min_value=0,
                    max_value=59,
                    value=current.daily_minutes_part,
                    step=5,
                    key=f"settings_avail_mins_{form_ver}",
                )
            st.caption(
                f"Current saved availability: **{current.formatted_daily_availability}** "
                "(allowed range: 15 minutes to 16 hours)."
            )

            days_off = st.multiselect(
                "Weekly Days Off",
                options=list(WEEKDAY_NAMES),
                default=current.weekly_days_off,
                key=f"settings_days_off_{form_ver}",
                help="Select days reserved for rest (default: none).",
            )

            st.write("")
            render_section_header(
                "Calendar Preferences",
                "Default daily start time used for chronological timelines and .ics calendar events.",
            )
            preferred_start = st.time_input(
                "Preferred Daily Study Start Time",
                value=time(hour=start_h, minute=start_m),
                step=900,
                key=f"settings_start_time_{form_ver}",
                help="Sessions start at this local time and export to UTC VEVENT timestamps in .ics calendars.",
            )

        with col_right:
            render_section_header(
                "Pomodoro Preferences",
                "Focus and break durations reflected in Focus Zone.",
            )
            p1, p2 = st.columns(2, gap="small")
            with p1:
                focus_dur = st.number_input(
                    "Focus Duration (min)",
                    min_value=10,
                    max_value=120,
                    value=current.focus_duration,
                    step=5,
                    key=f"settings_pomo_focus_{form_ver}",
                )
                long_dur = st.number_input(
                    "Long Break (min)",
                    min_value=5,
                    max_value=60,
                    value=current.long_break_duration,
                    step=5,
                    key=f"settings_pomo_long_{form_ver}",
                )
            with p2:
                short_dur = st.number_input(
                    "Short Break (min)",
                    min_value=1,
                    max_value=30,
                    value=current.short_break_duration,
                    step=1,
                    key=f"settings_pomo_short_{form_ver}",
                )
                long_interval = st.number_input(
                    "Long Break Interval (sessions)",
                    min_value=2,
                    max_value=10,
                    value=current.long_break_interval,
                    step=1,
                    key=f"settings_pomo_cycles_{form_ver}",
                )

            active_mode = get_active_theme_mode()
            active_tokens = get_theme_tokens(active_mode)
            theme_title = (
                "Active Theme: Warm Light & Indigo"
                if active_mode == "light"
                else "Active Theme: Dark Slate & Indigo"
            )
            st.write("")
            render_section_header(
                "Appearance",
                "Light and Dark modes adapt native widgets, charts, and timer visuals.",
            )
            render_info_card(
                title=theme_title,
                body=(
                    "Use Streamlit's native menu (top-right Settings > Choose app theme: "
                    "Light, Dark, or Use system setting). Charts, cards, and timer rings "
                    "sync automatically without altering study data or active timers."
                ),
                badge=active_mode.title(),
                badge_tone="accent",
                dot_color=str(active_tokens["accent"]),
            )

        st.divider()
        save_col, reset_col = st.columns([1.2, 1.0], gap="medium")
        with save_col:
            save_clicked = st.form_submit_button(
                "Save Settings",
                type="primary",
                icon=":material/save:",
                width="stretch",
            )
        with reset_col:
            reset_clicked = st.form_submit_button(
                "Reset to Defaults",
                icon=":material/restart_alt:",
                width="stretch",
            )

    if save_clicked:
        total_minutes = int(avail_hours) * 60 + int(avail_mins)
        candidate = UserSettings(
            daily_study_minutes=total_minutes,
            weekly_days_off=list(days_off),
            focus_duration=int(focus_dur),
            short_break_duration=int(short_dur),
            long_break_duration=int(long_dur),
            long_break_interval=int(long_interval),
            preferred_start_time=preferred_start.strftime("%H:%M"),
        )
        try:
            saved = save_settings(candidate, db_path=db_path)
        except PlannerError as exc:
            st.error(str(exc))
        else:
            st.session_state["confirm_reset_settings"] = False
            st.session_state["settings_flash_success"] = (
                f"Settings saved ({saved.formatted_daily_availability}/day, "
                f"Focus {saved.focus_duration}m, Start {saved.preferred_start_time})."
            )
            st.rerun()

    if reset_clicked:
        st.session_state["confirm_reset_settings"] = True
        st.rerun()

    if st.session_state.get("confirm_reset_settings"):
        with st.container(border=True):
            st.warning(
                "Reset all study availability and Pomodoro preferences back to defaults "
                "(4h 00m/day, no days off, 25/5/15m Pomodoro, 18:00 start)?"
            )
            c_yes, c_no = st.columns(2, gap="small")
            with c_yes:
                if st.button(
                    "Confirm Reset",
                    type="primary",
                    icon=":material/check:",
                    width="stretch",
                    key="confirm_reset_settings_btn",
                ):
                    try:
                        reset_settings(db_path=db_path)
                    except PlannerError as exc:
                        st.error(str(exc))
                    else:
                        st.session_state["confirm_reset_settings"] = False
                        _clear_settings_widget_state()
                        st.session_state["settings_form_version"] = form_ver + 1
                        st.session_state["settings_flash_success"] = (
                            "Settings reset to default values."
                        )
                        st.rerun()
            with c_no:
                if st.button(
                    "Cancel",
                    icon=":material/close:",
                    width="stretch",
                    key="cancel_reset_settings_btn",
                ):
                    st.session_state["confirm_reset_settings"] = False
                    st.rerun()

    st.write("")
    render_section_header(
        "Data Export",
        "Download your schedules, calendar events, study logs, analytics, and syllabus library.",
    )
    today = date.today()
    today_tag = today.isoformat()
    try:
        subjects = list_subjects(db_path=db_path)
        sessions = list_study_sessions(db_path=db_path)
        plan_entries = get_plan_entries_in_range("1900-01-01", "2999-12-31", db_path=db_path)
        topics_by_subject: dict[int, list[Topic]] = {
            s.id: list_topics(s.id, db_path=db_path)
            for s in subjects
            if s.id is not None
        }
    except PlannerError as exc:
        st.error(f"Could not prepare data exports: {exc}")
        return

    actual_seconds_by_key: dict[tuple[str, int], int] = {}
    for sess in sessions:
        for day_iso, sec in split_session_seconds_by_local_date(sess).items():
            key = (day_iso, sess.subject_id)
            actual_seconds_by_key[key] = actual_seconds_by_key.get(key, 0) + sec

    progress_report = compute_progress_report(
        subjects,
        sessions,
        plan_entries,
        current,
        preset=DateRangePreset.ALL_TIME,
        reference_date=today,
    )
    upcoming_ics = export_schedule_to_ics(
        plan_entries,
        subjects,
        current,
        start_date=today,
        grouping="subject_blocks",
        include_breaks=False,
    )

    with st.container(border=True):
        st.markdown("**Data Export Download Center**")
        st.caption(
            "All exports are generated dynamically in memory from SQLite with UTF-8 CSV "
            "spreadsheet compatibility or standard UTC `.ics` calendar formatting."
        )

        row1_left, row1_right = st.columns(2, gap="medium")
        with row1_left:
            st.caption(f"Full Study Schedule ({len(plan_entries)} planned block(s))")
            if plan_entries and subjects:
                st.download_button(
                    label="Full Schedule CSV",
                    data=export_schedule_csv(
                        plan_entries,
                        subjects,
                        current,
                        actual_seconds_by_key=actual_seconds_by_key,
                    ),
                    file_name=f"study-schedule-{today_tag}.csv",
                    mime="text/csv",
                    icon=":material/calendar_view_day:",
                    width="stretch",
                    key="settings_export_schedule_csv",
                )
            else:
                st.button(
                    "Full Schedule CSV (No plans saved)",
                    icon=":material/calendar_view_day:",
                    disabled=True,
                    width="stretch",
                    key="settings_export_schedule_csv_empty",
                )

        with row1_right:
            st.caption(f"Study Session History ({len(sessions)} logged session(s))")
            if sessions:
                st.download_button(
                    label="Session History CSV",
                    data=export_sessions_csv(sessions, subjects),
                    file_name=f"study-sessions-{today_tag}.csv",
                    mime="text/csv",
                    icon=":material/history:",
                    width="stretch",
                    key="settings_export_sessions_csv",
                )
            else:
                st.button(
                    "Session History CSV (No sessions logged)",
                    icon=":material/history:",
                    disabled=True,
                    width="stretch",
                    key="settings_export_sessions_csv_empty",
                )

        row2_left, row2_right = st.columns(2, gap="medium")
        with row2_left:
            perf_count = len(progress_report.subject_rows)
            st.caption(f"Subject Performance Summary ({perf_count} subject(s))")
            if progress_report.subject_rows:
                st.download_button(
                    label="Subject Performance CSV",
                    data=export_subject_performance_csv(progress_report.subject_rows),
                    file_name=f"subject-performance-{today_tag}.csv",
                    mime="text/csv",
                    icon=":material/analytics:",
                    width="stretch",
                    key="settings_export_perf_csv",
                )
            else:
                st.button(
                    "Subject Performance CSV (No subjects)",
                    icon=":material/analytics:",
                    disabled=True,
                    width="stretch",
                    key="settings_export_perf_csv_empty",
                )

        with row2_right:
            st.caption(f"Upcoming Calendar Events ({upcoming_ics.event_count} event(s))")
            if upcoming_ics.event_count > 0 and upcoming_ics.ics_bytes:
                st.download_button(
                    label="Upcoming Calendar (.ics)",
                    data=upcoming_ics.ics_bytes,
                    file_name=f"upcoming-study-calendar-{today_tag}.ics",
                    mime="text/calendar",
                    icon=":material/calendar_add_on:",
                    width="stretch",
                    key="settings_export_ics",
                )
            else:
                st.button(
                    "Upcoming Calendar (.ics) (No upcoming plans)",
                    icon=":material/calendar_add_on:",
                    disabled=True,
                    width="stretch",
                    key="settings_export_ics_empty",
                )

        total_topics = sum(len(v) for v in topics_by_subject.values())
        st.caption(f"Subjects & Topics Library ({len(subjects)} subject(s), {total_topics} topic(s))")
        if subjects:
            st.download_button(
                label="Subjects & Topics CSV",
                data=export_subjects_and_topics_csv(subjects, topics_by_subject),
                file_name=f"subjects-and-topics-{today_tag}.csv",
                mime="text/csv",
                icon=":material/menu_book:",
                width="stretch",
                key="settings_export_subjects_csv",
            )
        else:
            st.button(
                "Subjects & Topics CSV (No subjects added)",
                icon=":material/menu_book:",
                disabled=True,
                width="stretch",
                key="settings_export_subjects_csv_empty",
            )


render()
