"""Functional smart scheduling workspace with Focus Zone launch integration."""

from __future__ import annotations

from datetime import date, timedelta
from html import escape
import pandas as pd
import streamlit as st
from components.cards import (
    render_info_card,
    render_metric_card,
    render_schedule_allocation_row,
    render_timeline_slot_row,
)
from components.empty_state import render_empty_state
from components.layout import (
    PAGE_ROUTES,
    get_theme_tokens,
    render_html_block,
    render_page_header,
    render_section_header,
    status_pill_html,
)
from components.timer_state import format_duration_hms, get_or_init_timer
from planner.database import (
    apply_adaptive_replan,
    clear_future_schedule,
    compute_allocation_fingerprint,
    compute_preview_fingerprint,
    count_planned_days,
    get_active_db_path,
    get_plan_entries_by_date,
    get_plan_entries_in_range,
    get_schedule_consistency_status,
    get_settings,
    get_total_planned_minutes,
    init_db,
    list_study_sessions,
    list_subjects,
    save_schedule,
)
from planner.exporter import export_schedule_to_ics
from planner.models import PlanEntry, PlannerError, StudySession, Subject, UserSettings
from planner.progress import split_session_seconds_by_local_date
from planner.replanner import (
    ReplanPreview,
    build_adaptive_replan_preview,
    compute_replan_fingerprint,
)
from planner.scheduler import (
    build_daily_timeline,
    convert_minutes_to_focus_blocks,
    generate_schedule,
)


def _format_hours_minutes(total_minutes: int) -> str:
    hours, mins = divmod(total_minutes, 60)
    return f"{hours}h {mins:02d}m" if hours > 0 else f"{mins} min"


def _format_blocks_summary(allocated_minutes: int, focus_duration: int) -> str:
    breakdown = convert_minutes_to_focus_blocks(allocated_minutes, focus_duration)
    if breakdown.partial_block_minutes > 0 and breakdown.full_blocks > 0:
        return (
            f"{breakdown.full_blocks} full x {focus_duration}m + "
            f"1 partial x {breakdown.partial_block_minutes}m"
        )
    if breakdown.partial_block_minutes > 0:
        return f"1 partial x {breakdown.partial_block_minutes}m"
    return f"{breakdown.full_blocks} full x {focus_duration}m"


def _is_revision_day(subject: Subject, study_day: date) -> bool:
    return (date.fromisoformat(subject.exam_date) - study_day).days == 1


def _set_schedule_date(target_day: date) -> None:
    """Update the active Schedule date and queue sync for the date picker before widget creation."""
    st.session_state["schedule_selected_date"] = target_day
    st.session_state["schedule_date_picker_pending"] = target_day


def _run_and_persist_schedule(
    subjects: list[Subject],
    user_settings: UserSettings,
    start_day: date,
    db_path,
) -> None:
    try:
        result = generate_schedule(subjects, user_settings, start_date=start_day)
    except PlannerError as exc:
        st.session_state["schedule_flash_error"] = str(exc)
        return

    if not result.entries:
        st.session_state["schedule_flash_warning"] = (
            result.message or "No eligible study blocks could be generated."
        )
        return

    try:
        saved_count = save_schedule(
            result.entries,
            start_date=result.start_date,
            replace_future=True,
            allocation_fingerprint=compute_allocation_fingerprint(subjects, user_settings),
            preview_fingerprint=compute_preview_fingerprint(user_settings),
            db_path=db_path,
        )
    except PlannerError as exc:
        st.session_state["schedule_flash_error"] = str(exc)
        return

    st.session_state.pop("schedule_replan_preview", None)
    _set_schedule_date(start_day)
    st.session_state["schedule_flash_success"] = (
        f"Study plan generated ({saved_count} subject blocks from {result.start_date} "
        f"through {result.end_date})."
    )


def _render_daily_view(
    selected_day: date,
    subject_map: dict[int, Subject],
    subjects: list[Subject],
    user_settings: UserSettings,
    actual_seconds_by_key: dict[tuple[str, int], int],
    db_path,
) -> None:
    selected_iso = selected_day.isoformat()
    weekday_name = selected_day.strftime("%A")
    is_day_off = weekday_name in user_settings.weekly_days_off
    exams_today = [s for s in subjects if s.exam_date == selected_iso]
    day_entries = get_plan_entries_by_date(selected_iso, db_path=db_path)

    badges: list[str] = []
    if selected_day == date.today():
        badges.append(status_pill_html("Today", tone="accent"))
    if is_day_off:
        badges.append(status_pill_html("Weekly Day Off", tone="neutral"))
    for exam_subj in exams_today:
        badges.append(status_pill_html(f"Exam: {exam_subj.name}", tone="error"))

    render_html_block(
        f"<h3 style='display:flex; align-items:center; flex-wrap:wrap; gap:0.5rem; "
        f"margin:0.35rem 0 0.75rem 0; color:var(--ssp-text-primary);'>"
        f"{escape(selected_day.strftime('%A, %B %d, %Y'))} {' '.join(badges)}</h3>"
    )

    if exams_today:
        names = ", ".join(s.name for s in exams_today)
        st.info(
            f"Examination Day: {names}. Study time is not allocated to a subject on "
            "or after its examination date."
        )

    if not day_entries:
        if is_day_off:
            render_empty_state(
                title=f"{weekday_name} is configured as a rest day",
                description=(
                    "No study sessions are scheduled on weekly days off. Use the date "
                    "navigation controls above to inspect other days, or update days off "
                    "in Settings."
                ),
                icon_key="calendar",
            )
        else:
            render_empty_state(
                title="No study blocks scheduled for this date",
                description=(
                    "Either no study plan has been generated yet for this date, or all "
                    "eligible examinations occur on or before this day."
                ),
                icon_key="calendar",
                hint="Click 'Generate Study Plan' above to build your weighted schedule",
            )
        return

    total_day_minutes = sum(e.planned_minutes for e in day_entries)
    day_breakdowns = [
        convert_minutes_to_focus_blocks(
            e.planned_minutes, user_settings.focus_duration, subject_id=e.subject_id
        )
        for e in day_entries
    ]
    total_day_blocks = sum(b.total_blocks for b in day_breakdowns)

    render_section_header(
        "Planned Study Allocations",
        (
            f"{_format_hours_minutes(total_day_minutes)} focused study across "
            f"{len(day_entries)} subject(s) · {total_day_blocks} focus block(s)"
        ),
    )

    for entry in day_entries:
        subj = subject_map.get(entry.subject_id)
        if subj is None:
            continue
        days_left = (date.fromisoformat(subj.exam_date) - selected_day).days
        is_rev = _is_revision_day(subj, selected_day)
        breakdown = convert_minutes_to_focus_blocks(
            entry.planned_minutes, user_settings.focus_duration, subject_id=subj.id
        )
        blocks_text = _format_blocks_summary(entry.planned_minutes, user_settings.focus_duration)
        actual_sec = actual_seconds_by_key.get((selected_iso, subj.id), 0)
        actual_label = format_duration_hms(actual_sec) if actual_sec > 0 else "0m"
        meta = (
            f"Difficulty {subj.difficulty}/5 · {days_left}d until exam · "
            f"Actual logged: {actual_label}"
        )

        row_left, row_right = st.columns([2.7, 1.3], gap="small", vertical_alignment="center")
        with row_left:
            render_schedule_allocation_row(
                subject_name=subj.name,
                subject_color=subj.color,
                planned_minutes=entry.planned_minutes,
                blocks_summary=blocks_text,
                meta_text=meta,
                is_revision=is_rev,
            )
        with row_right:
            # Offer full block or remaining partial block cleanly
            block_options: list[int] = []
            if breakdown.full_blocks > 0:
                block_options.append(user_settings.focus_duration)
            if breakdown.partial_block_minutes > 0:
                block_options.append(breakdown.partial_block_minutes)

            chosen_minutes = (
                block_options[0] if len(block_options) == 1 else st.selectbox(
                    "Block",
                    options=block_options,
                    format_func=lambda m: (
                        f"{m}m (Full)"
                        if m == user_settings.focus_duration
                        else f"{m}m (Partial)"
                    ),
                    label_visibility="collapsed",
                    key=f"sched_block_choice_{selected_iso}_{subj.id}",
                )
            )
            if st.button(
                f"Start Focus ({chosen_minutes}m)",
                icon=":material/play_arrow:",
                width="stretch",
                key=f"sched_start_focus_{selected_iso}_{subj.id}",
            ):
                st.session_state["pending_focus_preset"] = {
                    "subject_id": subj.id,
                    "subject_name": subj.name,
                    "minutes": int(chosen_minutes),
                    "planned_date": selected_iso,
                }
                st.switch_page(PAGE_ROUTES["focus_zone"])

    st.write("")
    show_timeline = st.toggle(
        "Show chronological Pomodoro timeline",
        value=True,
        key="schedule_show_timeline",
    )
    if show_timeline:
        timeline = build_daily_timeline(day_entries, user_settings)
        render_section_header(
            "Chronological Timeline Preview",
            (
                f"Starts at {user_settings.preferred_start_time} · Ends at {timeline.end_time_label} · "
                f"Focused study: {_format_hours_minutes(timeline.total_focus_minutes)} · "
                f"Estimated break time: {_format_hours_minutes(timeline.total_break_minutes)} · "
                f"Total elapsed: {_format_hours_minutes(timeline.total_elapsed_minutes)}"
            ),
        )
        if timeline.warning_message:
            st.warning(timeline.warning_message)

        for slot in timeline.slots:
            if slot.slot_type == "focus" and slot.subject_id is not None:
                subj = subject_map.get(slot.subject_id)
                subj_name = subj.name if subj else f"Subject #{slot.subject_id}"
                subj_color = subj.color if subj else str(get_theme_tokens()["accent"])
                badge = "Partial Block" if slot.is_partial else "Focus"
                render_timeline_slot_row(
                    start_time=slot.start_time,
                    end_time=slot.end_time,
                    title=subj_name,
                    duration_minutes=slot.duration_minutes,
                    slot_type="focus",
                    dot_color=subj_color,
                    badge_text=badge,
                )
            else:
                render_timeline_slot_row(
                    start_time=slot.start_time,
                    end_time=slot.end_time,
                    title=slot.label,
                    duration_minutes=slot.duration_minutes,
                    slot_type="break",
                    badge_text="Break",
                )


def _render_weekly_view(
    selected_day: date,
    subject_map: dict[int, Subject],
    subjects: list[Subject],
    user_settings: UserSettings,
    actual_seconds_by_key: dict[tuple[str, int], int],
    db_path,
) -> None:
    week_start = selected_day - timedelta(days=selected_day.weekday())
    week_end = week_start + timedelta(days=6)
    week_entries = get_plan_entries_in_range(week_start, week_end, db_path=db_path)

    entries_by_day: dict[str, list[PlanEntry]] = {}
    for entry in week_entries:
        entries_by_day.setdefault(entry.date, []).append(entry)

    week_minutes = sum(e.planned_minutes for e in week_entries)
    week_active_days = len(entries_by_day)
    week_blocks = sum(
        convert_minutes_to_focus_blocks(e.planned_minutes, user_settings.focus_duration).total_blocks
        for e in week_entries
    )

    render_section_header(
        f"Week of {week_start.strftime('%b %d')} - {week_end.strftime('%b %d, %Y')}",
        (
            f"Weekly focused total: {_format_hours_minutes(week_minutes)} · "
            f"{week_active_days} active study day(s) · {week_blocks} estimated focus block(s)"
        ),
    )

    if not week_entries and not any(
        week_start.isoformat() <= s.exam_date <= week_end.isoformat() for s in subjects
    ):
        render_empty_state(
            title="No study blocks scheduled for this week",
            description=(
                "Use 'Generate Study Plan' above or navigate to another week using "
                "Prev / Next controls."
            ),
            icon_key="calendar",
        )
        return

    for offset in range(7):
        day_dt = week_start + timedelta(days=offset)
        day_iso = day_dt.isoformat()
        weekday_name = day_dt.strftime("%A")
        is_day_off = weekday_name in user_settings.weekly_days_off
        day_exams = [s for s in subjects if s.exam_date == day_iso]
        day_entries = entries_by_day.get(day_iso, [])
        day_total = sum(e.planned_minutes for e in day_entries)

        with st.container(border=True):
            head_left, head_right = st.columns([2.5, 1.5], vertical_alignment="center")
            with head_left:
                pill_parts: list[str] = []
                if day_dt == date.today():
                    pill_parts.append(status_pill_html("Today", tone="accent"))
                if is_day_off:
                    pill_parts.append(status_pill_html("Day Off", tone="neutral"))
                for ex in day_exams:
                    pill_parts.append(status_pill_html(f"Exam: {ex.name}", tone="error"))
                render_html_block(
                    f"<div style='display:flex; align-items:center; flex-wrap:wrap; gap:0.45rem;'>"
                    f"<strong style='color:var(--ssp-text-primary);'>{escape(day_dt.strftime('%a, %b %d'))}</strong>"
                    f"{' '.join(pill_parts)}</div>"
                )
            with head_right:
                summary_html = (
                    f"<strong>{_format_hours_minutes(day_total)}</strong> ({day_total} min)"
                    if day_total > 0
                    else "0 min planned"
                )
                render_html_block(
                    f"<div class='ssp-week-day-summary'>{summary_html}</div>"
                )

            if day_entries:
                for entry in day_entries:
                    subj = subject_map.get(entry.subject_id)
                    if subj is None:
                        continue
                    is_rev = _is_revision_day(subj, day_dt)
                    blocks_txt = _format_blocks_summary(
                        entry.planned_minutes, user_settings.focus_duration
                    )
                    actual_sec = actual_seconds_by_key.get((day_iso, subj.id), 0)
                    actual_txt = f" · Logged {format_duration_hms(actual_sec)}" if actual_sec > 0 else ""
                    render_schedule_allocation_row(
                        subject_name=subj.name,
                        subject_color=subj.color,
                        planned_minutes=entry.planned_minutes,
                        blocks_summary=blocks_txt,
                        meta_text=f"Diff {subj.difficulty}/5 · Exam {subj.exam_date}{actual_txt}",
                        is_revision=is_rev,
                    )
            elif is_day_off:
                st.caption("Rest day — no sessions scheduled.")
            elif day_exams:
                st.caption("Examination day — pre-exam study blocks completed prior to today.")
            else:
                st.caption("No study blocks scheduled.")


def _render_adaptive_replan_section(
    subjects: list[Subject],
    subject_map: dict[int, Subject],
    all_saved_entries: list[PlanEntry],
    sessions: list[StudySession],
    user_settings: UserSettings,
    db_path,
) -> None:
    """Render the interactive Adaptive Session-Aware Replanning workspace."""
    timer_snapshot = get_or_init_timer(db_path)
    timer_active = timer_snapshot.is_active
    today = date.today()
    default_replan_start = today + timedelta(days=1)

    is_open = bool(
        st.session_state.get("schedule_replan_open", False)
        or st.session_state.get("schedule_replan_preview") is not None
    )

    with st.expander("Adaptive Session-Aware Replan", expanded=is_open):
        st.caption(
            "Adjusts future study allocations from your last 7 completed days of logged "
            "study deficits (bounded multiplier 1.0x - 2.0x) while preserving today's "
            "completed sessions, weekly days off, and exam revision priority."
        )
        if timer_active:
            st.warning(
                "A Pomodoro timer is currently active or paused in Focus Zone. "
                "Previewing is non-destructive; applying a replan for tomorrow or later is "
                "allowed, while applying a replan that modifies today requires finishing or "
                "resetting the active session first."
            )

        r_date_col, r_btn_col = st.columns([1.2, 1.3], gap="small", vertical_alignment="bottom")
        with r_date_col:
            replan_start_day = st.date_input(
                "Replan Start Date",
                value=default_replan_start,
                min_value=today,
                help="Defaults to tomorrow so today's active/logged plan stays intact unless you choose today.",
                key="replan_start_date_input",
            )
        with r_btn_col:
            preview_clicked = st.button(
                "Generate Replan Preview",
                icon=":material/tune:",
                disabled=not subjects,
                width="stretch",
                key="replan_preview_btn",
            )

        if not subjects:
            st.info("Add at least one subject with a future examination date to run Adaptive Replan.")
            return

        if preview_clicked:
            try:
                generated_preview = build_adaptive_replan_preview(
                    subjects,
                    all_saved_entries,
                    sessions,
                    user_settings,
                    replan_start_date=replan_start_day,
                    reference_date=today,
                )
                st.session_state["schedule_replan_preview"] = generated_preview
                st.session_state["schedule_replan_open"] = True
                st.rerun()
            except PlannerError as exc:
                st.error(f"Could not build adaptive replan preview: {exc}")

        preview: ReplanPreview | None = st.session_state.get("schedule_replan_preview")
        if preview is None:
            return

        current_fingerprint = compute_replan_fingerprint(
            subjects,
            user_settings,
            all_saved_entries,
            sessions,
            preview.replan_start_date,
        )
        is_preview_stale = current_fingerprint != preview.input_fingerprint

        with st.container(border=True):
            st.markdown(
                f"**Adaptive Replan Preview** · Window starting `{preview.replan_start_date}` "
                f"(Deficit lookback: `{preview.lookback_start_date}` to `{preview.lookback_end_date}`)"
            )
            if is_preview_stale:
                st.warning(
                    "Underlying subjects, study sessions, settings, or schedule entries changed "
                    "since this preview was generated. Generate a fresh preview before applying."
                )

            if preview.replan_start_date == today.isoformat():
                st.info(
                    f"Today budget check: {preview.today_completed_minutes} min already logged today; "
                    f"{preview.today_remaining_budget_minutes} min remaining out of "
                    f"{preview.daily_budget_minutes} min/day."
                )

            for warn_msg in preview.warnings:
                st.warning(warn_msg)

            if preview.message:
                st.caption(preview.message)

            if preview.deficit_summaries:
                deficit_rows = [
                    {
                        "Subject": d.subject_name,
                        "Exam": d.exam_date,
                        "Planned (7d)": f"{round(d.historical_planned_seconds / 60)} min",
                        "Logged (7d)": f"{round(d.historical_actual_seconds / 60)} min",
                        "Missed": f"{d.missed_minutes} min",
                        "Boost": f"{d.priority_multiplier:.2f}x",
                    }
                    for d in preview.deficit_summaries
                ]
                st.caption("7-Day Historical Deficit Summary")
                st.dataframe(
                    pd.DataFrame(deficit_rows),
                    width="stretch",
                    hide_index=True,
                )

            if preview.day_diffs:
                diff_rows = []
                total_orig = 0
                total_prop = 0
                for diff in preview.day_diffs:
                    total_orig += diff.original_minutes
                    total_prop += diff.proposed_minutes
                    is_rev = (diff.subject_id, diff.date) in preview.revision_keys
                    diff_rows.append(
                        {
                            "Date": diff.date,
                            "Subject": diff.subject_name,
                            "Original (min)": diff.original_minutes,
                            "Proposed (min)": diff.proposed_minutes,
                            "Delta (min)": f"{diff.delta_minutes:+d}",
                            "Revision": "Yes" if is_rev else "No",
                        }
                    )
                changed_days = len({d.date for d in preview.day_diffs if d.delta_minutes != 0})
                st.caption(
                    f"Allocation Comparison: {len(preview.day_diffs)} day-subject rows across "
                    f"{changed_days} changed day(s) · Total {total_orig} -> {total_prop} min"
                )
                st.dataframe(
                    pd.DataFrame(diff_rows[:40]),
                    width="stretch",
                    hide_index=True,
                )
                if len(diff_rows) > 40:
                    st.caption(f"Showing first 40 of {len(diff_rows)} comparison rows.")

            a_col, c_col = st.columns(2, gap="small")
            with a_col:
                timer_blocks_today = (
                    timer_active and preview.replan_start_date == today.isoformat()
                )
                apply_disabled = (
                    is_preview_stale
                    or timer_blocks_today
                    or not preview.proposed_entries
                )
                if st.button(
                    "Apply Revised Plan",
                    type="primary",
                    icon=":material/check_circle:",
                    disabled=apply_disabled,
                    width="stretch",
                    key="replan_apply_btn",
                ):
                    try:
                        saved = apply_adaptive_replan(
                            preview,
                            is_timer_active=timer_active,
                            reference_date=today,
                            db_path=db_path,
                        )
                        st.session_state.pop("schedule_replan_preview", None)
                        st.session_state["schedule_replan_open"] = False
                        _set_schedule_date(date.fromisoformat(preview.replan_start_date))
                        st.session_state["schedule_flash_success"] = (
                            f"Adaptive replan applied ({saved} subject block(s) saved from "
                            f"{preview.replan_start_date})."
                        )
                    except PlannerError as exc:
                        st.session_state["schedule_flash_error"] = str(exc)
                    st.rerun()
            with c_col:
                if st.button(
                    "Cancel Preview",
                    icon=":material/close:",
                    width="stretch",
                    key="replan_cancel_btn",
                ):
                    st.session_state.pop("schedule_replan_preview", None)
                    st.rerun()


def _render_calendar_export_section(
    all_saved_entries: list[PlanEntry],
    subjects: list[Subject],
    user_settings: UserSettings,
) -> None:
    """Render the Schedule .ics Calendar Export workspace and import guide."""
    today = date.today()
    render_section_header(
        "Export Schedule to Calendar (.ics)",
        "Generate a standard UTC iCalendar (.ics) file for Google Calendar, Outlook, or Apple Calendar.",
    )

    with st.container(border=True):
        if not all_saved_entries:
            render_empty_state(
                title="No scheduled sessions available to export",
                description="Generate a study plan above before exporting calendar events.",
                icon_key="calendar",
            )
            return

        c_scope, c_group = st.columns(2, gap="small")
        with c_scope:
            scope_choice = st.selectbox(
                "Export Range",
                options=["today", "week", "all_remaining", "custom"],
                index=2,
                format_func=lambda v: {
                    "today": "Today's schedule",
                    "week": "Current week (Mon - Sun)",
                    "all_remaining": "All remaining scheduled dates",
                    "custom": "Custom date range",
                }[v],
                key="schedule_ics_scope",
            )
        with c_group:
            grouping_choice = st.selectbox(
                "Event Grouping",
                options=["subject_blocks", "individual_focus_blocks"],
                format_func=lambda v: {
                    "subject_blocks": "One event per subject block",
                    "individual_focus_blocks": "Individual Pomodoro focus blocks",
                }[v],
                key="schedule_ics_grouping",
            )
        include_breaks = st.checkbox(
            "Include break events",
            value=False,
            help="Exports Short Break / Long Break events alongside focus sessions.",
            key="schedule_ics_include_breaks",
        )

        export_start: date | None = None
        export_end: date | None = None
        if scope_choice == "today":
            export_start = today
            export_end = today
        elif scope_choice == "week":
            week_start = today - timedelta(days=today.weekday())
            export_start = week_start
            export_end = week_start + timedelta(days=6)
        elif scope_choice == "all_remaining":
            export_start = today
            export_end = None
        else:
            d1, d2 = st.columns(2, gap="small")
            with d1:
                export_start = st.date_input(
                    "Export Start Date",
                    value=today,
                    key="schedule_ics_custom_start",
                )
            with d2:
                export_end = st.date_input(
                    "Export End Date",
                    value=today + timedelta(days=6),
                    key="schedule_ics_custom_end",
                )

        if export_start is not None and export_end is not None and export_end < export_start:
            st.warning("Export End Date must be on or after Export Start Date.")
            return

        result = export_schedule_to_ics(
            all_saved_entries,
            subjects,
            user_settings,
            start_date=export_start,
            end_date=export_end,
            grouping=grouping_choice,
            include_breaks=include_breaks,
        )

        m1, m2, m3 = st.columns(3, gap="small")
        with m1:
            render_metric_card(
                "Calendar Events",
                str(result.event_count),
                f"{result.focus_event_count} focus · {result.break_event_count} break",
            )
        with m2:
            render_metric_card(
                "Focused Study Time",
                _format_hours_minutes(result.total_focus_minutes),
                f"{result.total_focus_minutes} focused min",
            )
        with m3:
            render_metric_card(
                "Serialization",
                "UTC VEVENT",
                f"Converted from {result.timezone_label}",
            )

        for warn_msg in result.warnings:
            st.warning(warn_msg)

        if result.event_count > 0 and result.ics_bytes:
            file_tag = f"{today.isoformat()}-{scope_choice}"
            st.download_button(
                label="Download Calendar (.ics)",
                data=result.ics_bytes,
                file_name=f"smart-study-schedule-{file_tag}.ics",
                mime="text/calendar",
                type="primary",
                icon=":material/calendar_add_on:",
                width="stretch",
                key="schedule_ics_download_btn",
            )
        else:
            st.info(
                "No scheduled study sessions fall within the selected export range. "
                "Adjust the Export Range or generate a schedule first."
            )

        with st.expander("Calendar Import Instructions", expanded=False):
            st.markdown(
                "- **Google Calendar:** Open Settings > Import & export > Import, choose the downloaded `.ics` file, and pick your target calendar.\n"
                "- **Microsoft Outlook:** Open Calendar > Add calendar > Upload from file, then browse for the `.ics` file.\n"
                "- **Apple Calendar:** Double-click the `.ics` file or choose File > Import and select the destination calendar."
            )


def render() -> None:
    """Render the functional Schedule page."""
    db_path = get_active_db_path()
    try:
        init_db(db_path)
        user_settings = get_settings(db_path=db_path)
        subjects = list_subjects(db_path=db_path)
        sessions = list_study_sessions(db_path=db_path)
        consistency = get_schedule_consistency_status(db_path=db_path)
    except PlannerError as exc:
        st.error(f"Could not load schedule data: {exc}")
        return

    subject_map = {s.id: s for s in subjects if s.id is not None}

    if "schedule_selected_date" not in st.session_state:
        st.session_state["schedule_selected_date"] = date.today()
    if st.session_state.pop("schedule_open_replan", False):
        st.session_state["schedule_replan_open"] = True

    render_page_header(
        title="Schedule",
        subtitle=(
            "Weighted day-by-day study schedule prioritizing subject difficulty, "
            "examination urgency, weekly rest days, and Pomodoro focus blocks."
        ),
        badge="Smart Scheduler Active" if consistency.has_plan else "Ready to Generate",
        badge_tone="success" if consistency.has_plan else "accent",
    )

    for flash_key, fn in (
        ("schedule_flash_success", st.success),
        ("schedule_flash_warning", st.warning),
        ("schedule_flash_error", st.error),
    ):
        msg = st.session_state.pop(flash_key, None)
        if msg:
            fn(msg)

    if consistency.is_stale:
        st.warning(
            "Schedule out of date: your subjects, examination dates, difficulty "
            "ratings, daily availability, or weekly days off changed since this plan "
            "was generated. Click 'Generate Study Plan' to update your future schedule."
        )
    elif consistency.preview_changed:
        st.info(
            "Pomodoro or start-time settings were updated. Focus block breakdowns and "
            "chronological timelines below already reflect your latest Settings without "
            "needing to regenerate allocations."
        )

    days_off_label = (
        ", ".join(user_settings.weekly_days_off)
        if user_settings.weekly_days_off
        else "None"
    )
    ctrl_date, ctrl_gen = st.columns([1.0, 1.4], gap="small", vertical_alignment="bottom")
    with ctrl_date:
        plan_start_day = st.date_input(
            "Plan Start Date",
            value=date.today(),
            key="schedule_plan_start_date",
        )
    with ctrl_gen:
        generate_clicked = st.button(
            "Generate Study Plan",
            type="primary",
            icon=":material/auto_awesome:",
            width="stretch",
            key="schedule_generate_btn",
        )

    ctrl_replan, ctrl_clear = st.columns(2, gap="small")
    with ctrl_replan:
        replan_toggle_clicked = st.button(
            "Adaptive Replan",
            icon=":material/tune:",
            disabled=not subjects,
            width="stretch",
            key="schedule_toggle_replan_btn",
        )
        if replan_toggle_clicked:
            st.session_state["schedule_replan_open"] = not bool(
                st.session_state.get("schedule_replan_open", False)
            )
            st.rerun()
    with ctrl_clear:
        clear_clicked = st.button(
            "Clear Future Plan",
            icon=":material/delete_sweep:",
            disabled=not consistency.has_future_plan,
            width="stretch",
            key="schedule_clear_btn",
        )

    st.caption(
        f"Focused-study budget: {user_settings.daily_study_minutes} min/day "
        f"({user_settings.formatted_daily_availability}) · Start {user_settings.preferred_start_time} · "
        f"Days off: {days_off_label} · Focus block: {user_settings.focus_duration} min "
        "(break time is added on top of your focused-study budget). "
        "Adaptive Replan adjusts future blocks from 7-day study deficits; Calendar Export creates UTC .ics files."
    )

    if generate_clicked:
        existing_from_start = count_planned_days(start_date=plan_start_day, db_path=db_path)
        if existing_from_start > 0:
            st.session_state["confirm_replace_plan"] = True
            st.session_state["confirm_replace_start"] = plan_start_day.isoformat()
            st.session_state["confirm_clear_plan"] = False
            st.rerun()
        else:
            _run_and_persist_schedule(subjects, user_settings, plan_start_day, db_path)
            st.rerun()

    if clear_clicked:
        st.session_state["confirm_clear_plan"] = True
        st.session_state["confirm_replace_plan"] = False
        st.rerun()

    if st.session_state.get("confirm_replace_plan"):
        replace_start_iso = st.session_state.get(
            "confirm_replace_start", plan_start_day.isoformat()
        )
        with st.container(border=True):
            st.warning(
                f"Replace existing scheduled entries on or after {replace_start_iso}? "
                "Historical schedule entries prior to that date will be preserved."
            )
            r_yes, r_no = st.columns(2, gap="small")
            with r_yes:
                if st.button(
                    "Confirm Replace",
                    type="primary",
                    icon=":material/check:",
                    width="stretch",
                    key="confirm_replace_plan_btn",
                ):
                    st.session_state["confirm_replace_plan"] = False
                    _run_and_persist_schedule(
                        subjects,
                        user_settings,
                        date.fromisoformat(replace_start_iso),
                        db_path,
                    )
                    st.rerun()
            with r_no:
                if st.button(
                    "Cancel",
                    icon=":material/close:",
                    width="stretch",
                    key="cancel_replace_plan_btn",
                ):
                    st.session_state["confirm_replace_plan"] = False
                    st.rerun()

    if st.session_state.get("confirm_clear_plan"):
        with st.container(border=True):
            st.warning(
                f"Clear all future schedule entries from {date.today().isoformat()} onward? "
                "Subjects, topics, and past entries will remain intact."
            )
            c_yes, c_no = st.columns(2, gap="small")
            with c_yes:
                if st.button(
                    "Confirm Clear",
                    type="primary",
                    icon=":material/delete_forever:",
                    width="stretch",
                    key="confirm_clear_plan_btn",
                ):
                    deleted = clear_future_schedule(date.today(), db_path=db_path)
                    st.session_state["confirm_clear_plan"] = False
                    st.session_state.pop("schedule_replan_preview", None)
                    st.session_state["schedule_flash_success"] = (
                        f"Cleared {deleted} future schedule entry(s)."
                    )
                    st.rerun()
            with c_no:
                if st.button(
                    "Cancel",
                    icon=":material/close:",
                    width="stretch",
                    key="cancel_clear_plan_btn",
                ):
                    st.session_state["confirm_clear_plan"] = False
                    st.rerun()

    total_planned_mins = get_total_planned_minutes(db_path=db_path)
    planned_days = count_planned_days(db_path=db_path)
    all_saved_entries: list[PlanEntry] = []
    if planned_days > 0:
        all_saved_entries = get_plan_entries_in_range("1900-01-01", "2999-12-31", db_path=db_path)

    _render_adaptive_replan_section(
        subjects=subjects,
        subject_map=subject_map,
        all_saved_entries=all_saved_entries,
        sessions=sessions,
        user_settings=user_settings,
        db_path=db_path,
    )
    scheduled_subject_ids = {e.subject_id for e in all_saved_entries}
    estimated_blocks = sum(
        convert_minutes_to_focus_blocks(e.planned_minutes, user_settings.focus_duration).total_blocks
        for e in all_saved_entries
    )

    m1, m2, m3 = st.columns(3, gap="small")
    with m1:
        render_metric_card(
            "Daily Available",
            f"{user_settings.daily_study_minutes} min",
            user_settings.formatted_daily_availability,
        )
    with m2:
        render_metric_card(
            "Scheduled Hours",
            f"{total_planned_mins / 60:.1f} hrs",
            f"{total_planned_mins} total min",
        )
    with m3:
        render_metric_card(
            "Planned Days",
            str(planned_days),
            f"Days off: {days_off_label}",
        )

    m4, m5 = st.columns(2, gap="small")
    with m4:
        render_metric_card(
            "Scheduled Subjects",
            str(len(scheduled_subject_ids)),
            f"of {len(subjects)} saved",
        )
    with m5:
        render_metric_card(
            "Focus Blocks",
            str(estimated_blocks),
            f"{user_settings.focus_duration} min target block",
        )

    st.write("")

    nav_buttons_col, nav_picker = st.columns(
        [2.0, 1.1],
        gap="small",
        vertical_alignment="bottom",
    )
    current_selected: date = st.session_state["schedule_selected_date"]
    with nav_buttons_col:
        nav_prev, nav_today, nav_next = st.columns(3, gap="small")
        with nav_prev:
            if st.button(
                "Prev",
                icon=":material/chevron_left:",
                width="stretch",
                key="schedule_prev_day",
                help="View previous day",
            ):
                _set_schedule_date(current_selected - timedelta(days=1))
                st.rerun()
        with nav_today:
            if st.button(
                "Today",
                icon=":material/today:",
                width="stretch",
                key="schedule_jump_today",
                help="Jump to today",
            ):
                _set_schedule_date(date.today())
                st.rerun()
        with nav_next:
            if st.button(
                "Next",
                icon=":material/chevron_right:",
                width="stretch",
                key="schedule_next_day",
                help="View next day",
            ):
                _set_schedule_date(current_selected + timedelta(days=1))
                st.rerun()
    with nav_picker:
        pending_picked = st.session_state.pop("schedule_date_picker_pending", None)
        if pending_picked is not None:
            st.session_state["schedule_date_picker"] = pending_picked
        elif "schedule_date_picker" not in st.session_state:
            st.session_state["schedule_date_picker"] = current_selected
        picked = st.date_input(
            "Selected Date",
            key="schedule_date_picker",
        )
        if picked != current_selected:
            st.session_state["schedule_selected_date"] = picked
            st.rerun()

    st.write("")
    actual_seconds_by_key: dict[tuple[str, int], int] = {}
    for sess in sessions:
        for d_iso, sec in split_session_seconds_by_local_date(sess).items():
            key = (d_iso, sess.subject_id)
            actual_seconds_by_key[key] = actual_seconds_by_key.get(key, 0) + sec

    daily_tab, weekly_tab = st.tabs(["Daily Schedule", "Weekly Overview"])

    with daily_tab:
        _render_daily_view(
            st.session_state["schedule_selected_date"],
            subject_map,
            subjects,
            user_settings,
            actual_seconds_by_key,
            db_path,
        )

    with weekly_tab:
        w_prev, w_curr, w_next = st.columns(3, gap="small")
        with w_prev:
            if st.button(
                "Prev Week",
                icon=":material/keyboard_double_arrow_left:",
                width="stretch",
                key="schedule_prev_week",
            ):
                _set_schedule_date(current_selected - timedelta(days=7))
                st.rerun()
        with w_curr:
            if st.button(
                "This Week",
                icon=":material/date_range:",
                width="stretch",
                key="schedule_this_week",
            ):
                _set_schedule_date(date.today())
                st.rerun()
        with w_next:
            if st.button(
                "Next Week",
                icon=":material/keyboard_double_arrow_right:",
                width="stretch",
                key="schedule_next_week",
            ):
                _set_schedule_date(current_selected + timedelta(days=7))
                st.rerun()

        st.write("")
        _render_weekly_view(
            st.session_state["schedule_selected_date"],
            subject_map,
            subjects,
            user_settings,
            actual_seconds_by_key,
            db_path,
        )

    st.write("")
    _render_calendar_export_section(
        all_saved_entries=all_saved_entries,
        subjects=subjects,
        user_settings=user_settings,
    )

    st.write("")
    render_section_header(
        "Subject Color Indicators",
        "Active subject tags loaded from your local SQLite database.",
    )
    if subjects:
        for idx in range(0, len(subjects), 4):
            row_cols = st.columns(4, gap="medium")
            for col, subj in zip(row_cols, subjects[idx : idx + 4]):
                with col:
                    render_info_card(
                        title=subj.name,
                        body=f"Exam: {subj.exam_date} · Difficulty {subj.difficulty}/5",
                        badge=f"{subj.completed_topics}/{subj.total_topics} topics"
                        if subj.total_topics > 0
                        else "No topics",
                        badge_tone="neutral",
                        dot_color=subj.color,
                    )
    else:
        render_empty_state(
            title="No subject colors configured yet",
            description=(
                "Add subjects in the Subjects workspace to see their assigned color "
                "indicators here."
            ),
            icon_key="book",
        )


render()
