"""Functional Pomodoro Focus Zone workspace backed by SQLite."""

from __future__ import annotations

from datetime import datetime
from html import escape
import streamlit as st
from components.cards import (
    render_info_card,
    render_metric_card,
    render_session_record_row,
)
from components.charts import render_pomodoro_ring
from components.empty_state import render_empty_state
from components.layout import (
    PAGE_ROUTES,
    get_theme_tokens,
    render_html_block,
    render_page_header,
    render_section_header,
    status_pill_html,
)
from components.timer_state import (
    format_duration_hms,
    persist_pending_session,
    reconcile_timer_state,
)
from planner.database import (
    count_planned_days,
    get_active_db_path,
    get_recent_sessions,
    get_settings,
    get_today_study_summary,
    init_db,
    list_subjects,
)
from planner.models import PlannerError, Subject
from planner.pomodoro import PomodoroTimer, TimerMode, TimerStatus

def _mode_color(mode: TimerMode) -> str:
    tokens = get_theme_tokens()
    return {
        TimerMode.FOCUS: str(tokens["accent"]),
        TimerMode.SHORT_BREAK: str(tokens["success"]),
        TimerMode.LONG_BREAK: str(tokens["warning"]),
    }[mode]

MODE_OPTION_MAP: dict[str, TimerMode] = {
    "Focus": TimerMode.FOCUS,
    "Short Break": TimerMode.SHORT_BREAK,
    "Long Break": TimerMode.LONG_BREAK,
}

MODE_LABEL_REVERSE: dict[TimerMode, str] = {v: k for k, v in MODE_OPTION_MAP.items()}


def _apply_preset_to_idle_timer(
    timer: PomodoroTimer,
    preset: dict,
    user_settings,
) -> None:
    """Apply a Schedule-launched preset onto an IDLE timer without auto-starting."""
    timer.configure_idle(
        mode=TimerMode.FOCUS,
        subject_id=int(preset["subject_id"]),
        planned_minutes_override=int(preset["minutes"]),
        planned_study_date=preset.get("planned_date"),
    )
    st.session_state["focus_mode_control"] = "Focus"
    st.session_state["focus_subject_selector"] = int(preset["subject_id"])
    st.session_state["focus_loaded_preset_info"] = (
        f"Loaded {preset['minutes']}-minute scheduled block for {preset['subject_name']} "
        f"({preset.get('planned_date', 'today')}). Click Start when ready."
    )
    timer.sync_idle_config(user_settings)


def _format_local_time(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%b %d · %H:%M")
    except ValueError:
        return iso_str


def render() -> None:
    """Render the functional Focus Zone Pomodoro workspace."""
    db_path = get_active_db_path()
    try:
        init_db(db_path)
        user_settings = get_settings(db_path=db_path)
        subjects = list_subjects(db_path=db_path)
        timer = reconcile_timer_state(db_path)
        today_summary = get_today_study_summary(db_path=db_path)
        recent_sessions = get_recent_sessions(limit=5, db_path=db_path)
        has_any_plan = count_planned_days(db_path=db_path) > 0
    except PlannerError as exc:
        st.error(f"Could not load Focus Zone: {exc}")
        return

    subject_map: dict[int, Subject] = {
        s.id: s for s in subjects if s.id is not None
    }

    # Ensure an idle timer auto-selects the first available subject before rendering controls
    if not timer.is_active and timer.subject_id not in subject_map:
        timer.subject_id = next(iter(subject_map), None)

    # Handle incoming Schedule -> Focus Zone preset safely without overwriting active timers
    incoming_preset = st.session_state.pop("pending_focus_preset", None)
    if incoming_preset is not None:
        if timer.is_active:
            st.session_state["focus_conflict_preset"] = incoming_preset
        else:
            try:
                _apply_preset_to_idle_timer(timer, incoming_preset, user_settings)
            except PlannerError as exc:
                st.error(str(exc))

    render_page_header(
        title="Focus Zone",
        subtitle=(
            "Pomodoro study workspace with timestamp-accurate countdown, automatic "
            "session logging, and cycle tracking."
        ),
        badge="Timer Ready" if timer.status == TimerStatus.IDLE else timer.status.value.title(),
        badge_tone={
            TimerStatus.IDLE: "accent",
            TimerStatus.RUNNING: "accent",
            TimerStatus.PAUSED: "warning",
            TimerStatus.COMPLETED: "success",
        }[timer.status],
    )

    # Display completion, error, or retry banners
    completion_notice = st.session_state.pop("timer_completion_notice", None)
    if completion_notice:
        st.success(completion_notice)

    deleted_err = st.session_state.get("timer_deleted_subject_error")
    if deleted_err:
        st.error(deleted_err)
        if st.button("Dismiss Unlogged Session", key="dismiss_deleted_session_btn"):
            timer.mark_logged()
            timer.reset(new_settings=user_settings)
            st.session_state.pop("timer_deleted_subject_error", None)
            st.session_state.pop("timer_missing_subject", None)
            st.rerun()

    log_err = st.session_state.get("timer_log_error")
    if log_err and timer.pending_log is not None:
        st.error(log_err)
        if st.button("Retry Save Session", type="primary", key="retry_save_session_btn"):
            saved, notice, _ = persist_pending_session(timer, db_path)
            if saved and notice:
                st.session_state["timer_completion_notice"] = notice
            st.rerun()

    if st.session_state.get("timer_missing_subject") and timer.is_active:
        st.warning(
            "The subject assigned to your active focus timer was deleted. Reset the "
            "timer before starting a new session; this session cannot be logged to the deleted subject."
        )
        if st.button("Stop & Reset Active Timer", type="primary", key="reset_missing_subj_btn"):
            timer.reset(new_settings=user_settings)
            st.session_state.pop("timer_missing_subject", None)
            st.rerun()

    # Schedule-to-Focus-Zone active timer conflict banner
    conflict_preset = st.session_state.get("focus_conflict_preset")
    if conflict_preset is not None:
        with st.container(border=True):
            st.warning(
                f"A timer is currently {timer.status.value}. Resume your active session "
                f"or explicitly stop it to load the {conflict_preset['minutes']}-minute "
                f"scheduled block for {conflict_preset['subject_name']}."
            )
            c_res, c_stop = st.columns(2, gap="small")
            with c_res:
                if st.button(
                    "Resume Active Timer",
                    type="primary",
                    width="stretch",
                    key="conflict_resume_btn",
                ):
                    st.session_state.pop("focus_conflict_preset", None)
                    st.rerun()
            with c_stop:
                if st.button(
                    "Stop Current & Load Scheduled Block",
                    width="stretch",
                    key="conflict_replace_btn",
                ):
                    st.session_state.pop("focus_conflict_preset", None)
                    st.session_state["confirm_reset_timer"] = False
                    st.session_state["confirm_finish_early"] = False
                    timer.reset(new_settings=user_settings)
                    _apply_preset_to_idle_timer(timer, conflict_preset, user_settings)
                    st.rerun()

    preset_info = st.session_state.pop("focus_loaded_preset_info", None)
    if preset_info:
        st.info(preset_info)

    timer_col, details_col = st.columns([1.65, 1.0], gap="medium", vertical_alignment="top")

    with timer_col:
        # Sync any mode change triggered after widget creation on the previous run
        pending_mode_label = st.session_state.pop("focus_mode_pending_sync", None)
        if pending_mode_label is not None:
            st.session_state["focus_mode_control"] = pending_mode_label

        # Mode selector: enabled only when IDLE
        mode_disabled = timer.is_active or timer.status == TimerStatus.COMPLETED
        current_mode_label = MODE_LABEL_REVERSE[timer.mode]
        selected_label = st.segmented_control(
            "Session Mode",
            options=list(MODE_OPTION_MAP.keys()),
            default=current_mode_label,
            disabled=mode_disabled,
            width="stretch",
            wrap=True,
            key="focus_mode_control",
            help="Stop or complete the current session before switching modes.",
        )
        if not mode_disabled and selected_label:
            chosen_mode = MODE_OPTION_MAP[selected_label]
            if chosen_mode != timer.mode:
                timer.configure_idle(
                    mode=chosen_mode,
                    subject_id=timer.subject_id,
                )
                st.rerun()

        # Live fragment updates ONLY the timer ring and status line every 1s while running
        @st.fragment(run_every=1 if timer.status == TimerStatus.RUNNING else None)
        def _render_live_timer_ring() -> None:
            completed_now = timer.reconcile()
            if completed_now or timer.pending_log is not None:
                if timer.pending_log is not None:
                    saved, notice, err = persist_pending_session(timer, db_path)
                    if saved and notice:
                        st.session_state["timer_completion_notice"] = notice
                        st.session_state["timer_should_toast"] = notice
                    elif err:
                        st.session_state["timer_log_error"] = err
                elif timer.mode in {TimerMode.SHORT_BREAK, TimerMode.LONG_BREAK}:
                    notice = (
                        f"{timer.mode.display_label} completed! "
                        "Ready for your next focus session."
                    )
                    st.session_state["timer_completion_notice"] = notice
                    st.session_state["timer_should_toast"] = notice
                st.rerun()

            accent = _mode_color(timer.mode)
            render_pomodoro_ring(
                time_display=timer.formatted_remaining(),
                mode_label=timer.mode.display_label,
                progress_ratio=timer.progress_ratio(),
                accent_color=accent,
            )

            active_subj = (
                subject_map.get(timer.subject_id)
                if timer.subject_id is not None
                else None
            )
            status_tone = {
                TimerStatus.IDLE: "neutral",
                TimerStatus.RUNNING: "accent",
                TimerStatus.PAUSED: "warning",
                TimerStatus.COMPLETED: "success",
            }[timer.status]
            pill_html = status_pill_html(timer.status.value.title(), tone=status_tone)
            subj_caption = (
                f"Subject: {active_subj.name}"
                if timer.mode == TimerMode.FOCUS and active_subj is not None
                else ("No subject selected" if timer.mode == TimerMode.FOCUS else "Break interval")
            )
            planned_mins = round(timer.planned_seconds / 60)
            render_html_block(
                f"<div style='text-align:center; margin-top: 0.5rem;'>{pill_html} "
                f"<span style='color: var(--ssp-text-secondary); font-size: 0.88rem; margin-left: 0.35rem;'>"
                f"{escape(subj_caption)} &middot; {planned_mins} min target</span></div>"
            )

        _render_live_timer_ring()
        st.write("")

        # Timer Action Controls
        if timer.status == TimerStatus.IDLE:
            can_start = (
                timer.mode != TimerMode.FOCUS
                or (
                    timer.subject_id is not None
                    and timer.subject_id in subject_map
                )
            )
            is_break_idle = timer.mode in {TimerMode.SHORT_BREAK, TimerMode.LONG_BREAK}
            is_custom_dur = (
                timer.planned_seconds != timer.config.duration_seconds(timer.mode)
            )
            if is_break_idle or is_custom_dur:
                c1, c2 = st.columns(2, gap="small")
                with c1:
                    if st.button(
                        "Start",
                        type="primary",
                        icon=":material/play_arrow:",
                        disabled=not can_start,
                        width="stretch",
                        key="timer_start_btn",
                    ):
                        try:
                            timer.start(subject_id=timer.subject_id)
                        except PlannerError as exc:
                            st.error(str(exc))
                        else:
                            st.rerun()
                with c2:
                    if is_break_idle:
                        if st.button(
                            "Skip Break",
                            icon=":material/skip_next:",
                            width="stretch",
                            key="timer_skip_break_btn",
                        ):
                            timer.skip_break(new_settings=user_settings)
                            st.session_state["focus_mode_pending_sync"] = "Focus"
                            st.rerun()
                    else:
                        if st.button(
                            "Reset Duration",
                            icon=":material/replay:",
                            width="stretch",
                            key="timer_idle_reset_btn",
                        ):
                            timer.reset(new_settings=user_settings)
                            st.rerun()
            else:
                if st.button(
                    "Start Focus",
                    type="primary",
                    icon=":material/play_arrow:",
                    disabled=not can_start,
                    width="stretch",
                    key="timer_start_btn",
                ):
                    try:
                        timer.start(subject_id=timer.subject_id)
                    except PlannerError as exc:
                        st.error(str(exc))
                    else:
                        st.rerun()

            if timer.mode == TimerMode.FOCUS and not can_start:
                st.caption("Select or add a subject on the right before starting a focus session.")

        elif timer.status == TimerStatus.RUNNING:
            if st.button(
                "Pause",
                type="primary",
                icon=":material/pause:",
                width="stretch",
                key="timer_pause_btn",
            ):
                timer.pause()
                st.rerun()
            c1, c2 = st.columns(2, gap="small")
            with c1:
                if timer.mode == TimerMode.FOCUS:
                    if st.button(
                        "Finish Early",
                        icon=":material/stop_circle:",
                        width="stretch",
                        key="timer_finish_early_btn",
                    ):
                        st.session_state["confirm_finish_early"] = True
                        st.session_state["confirm_reset_timer"] = False
                        st.rerun()
                else:
                    if st.button(
                        "Skip Break",
                        icon=":material/skip_next:",
                        width="stretch",
                        key="timer_skip_break_running_btn",
                    ):
                        timer.skip_break(new_settings=user_settings)
                        st.session_state["focus_mode_pending_sync"] = "Focus"
                        st.rerun()
            with c2:
                if st.button(
                    "Reset Timer",
                    icon=":material/replay:",
                    width="stretch",
                    key="timer_reset_running_btn",
                ):
                    st.session_state["confirm_reset_timer"] = True
                    st.session_state["confirm_finish_early"] = False
                    st.rerun()

        elif timer.status == TimerStatus.PAUSED:
            if st.button(
                "Resume",
                type="primary",
                icon=":material/play_arrow:",
                width="stretch",
                key="timer_resume_btn",
            ):
                timer.resume()
                st.rerun()
            c1, c2 = st.columns(2, gap="small")
            with c1:
                if timer.mode == TimerMode.FOCUS:
                    if st.button(
                        "Finish Early",
                        icon=":material/stop_circle:",
                        width="stretch",
                        key="timer_finish_early_paused_btn",
                    ):
                        st.session_state["confirm_finish_early"] = True
                        st.session_state["confirm_reset_timer"] = False
                        st.rerun()
                else:
                    if st.button(
                        "Skip Break",
                        icon=":material/skip_next:",
                        width="stretch",
                        key="timer_skip_break_paused_btn",
                    ):
                        timer.skip_break(new_settings=user_settings)
                        st.session_state["focus_mode_pending_sync"] = "Focus"
                        st.rerun()
            with c2:
                if st.button(
                    "Reset Timer",
                    icon=":material/replay:",
                    width="stretch",
                    key="timer_reset_paused_btn",
                ):
                    if timer.elapsed_seconds() > 0:
                        st.session_state["confirm_reset_timer"] = True
                        st.session_state["confirm_finish_early"] = False
                        st.rerun()
                    else:
                        timer.reset(new_settings=user_settings)
                        st.rerun()

        elif timer.status == TimerStatus.COMPLETED:
            suggested_mode = timer.suggested_next_mode()
            suggested_label = MODE_LABEL_REVERSE[suggested_mode]
            suggested_mins = getattr(
                user_settings,
                {
                    TimerMode.FOCUS: "focus_duration",
                    TimerMode.SHORT_BREAK: "short_break_duration",
                    TimerMode.LONG_BREAK: "long_break_duration",
                }[suggested_mode],
            )
            with st.container(border=True):
                st.markdown(
                    f"**Next Recommended Session:** {suggested_mode.display_label} "
                    f"({suggested_mins} min)"
                )
                n1, n2 = st.columns(2, gap="small")
                with n1:
                    if st.button(
                        f"Prepare {suggested_label}",
                        type="primary",
                        icon=":material/arrow_forward:",
                        width="stretch",
                        key="timer_prepare_next_btn",
                    ):
                        timer.prepare_next_session(
                            new_settings=user_settings,
                            mode=suggested_mode,
                            subject_id=timer.subject_id,
                        )
                        st.session_state["focus_mode_pending_sync"] = suggested_label
                        st.rerun()
                with n2:
                    can_direct_start = (
                        suggested_mode != TimerMode.FOCUS
                        or (timer.subject_id is not None and timer.subject_id in subject_map)
                    )
                    if st.button(
                        "Start Now",
                        icon=":material/play_arrow:",
                        disabled=not can_direct_start,
                        width="stretch",
                        key="timer_start_next_btn",
                    ):
                        timer.prepare_next_session(
                            new_settings=user_settings,
                            mode=suggested_mode,
                            subject_id=timer.subject_id,
                        )
                        st.session_state["focus_mode_pending_sync"] = suggested_label
                        timer.start(subject_id=timer.subject_id)
                        st.rerun()

        # Confirm Finish Early
        if st.session_state.get("confirm_finish_early") and timer.is_active:
            elapsed_sec = int(timer.elapsed_seconds())
            elapsed_label = format_duration_hms(elapsed_sec)
            will_log = elapsed_sec >= 60
            with st.container(border=True):
                if will_log:
                    st.warning(
                        f"Finish this focus session early? Actual focused time: "
                        f"**{elapsed_label}**. This will be logged as an early-finished "
                        "session without advancing your full-focus cycle count."
                    )
                else:
                    st.warning(
                        f"Actual focused time is **{elapsed_label}** (under 1 minute). "
                        "Sessions under 1 minute are not logged to study history."
                    )
                fe_yes, fe_no = st.columns(2, gap="small")
                with fe_yes:
                    if st.button(
                        "Confirm Finish Early",
                        type="primary",
                        width="stretch",
                        key="confirm_finish_early_btn",
                    ):
                        st.session_state["confirm_finish_early"] = False
                        payload = timer.finish_early()
                        if payload is not None:
                            saved, notice, err = persist_pending_session(timer, db_path)
                            if saved and notice:
                                st.session_state["timer_completion_notice"] = notice
                            elif err:
                                st.session_state["timer_log_error"] = err
                        else:
                            st.session_state["timer_completion_notice"] = (
                                "Session ended before 1 minute of focus time (not logged)."
                            )
                        st.rerun()
                with fe_no:
                    if st.button(
                        "Keep Studying",
                        width="stretch",
                        key="cancel_finish_early_btn",
                    ):
                        st.session_state["confirm_finish_early"] = False
                        st.rerun()

        # Confirm Reset
        if st.session_state.get("confirm_reset_timer") and timer.is_active:
            elapsed_label = format_duration_hms(int(timer.elapsed_seconds()))
            with st.container(border=True):
                st.warning(
                    f"Reset active timer ({elapsed_label} elapsed)? Progress in this "
                    "session will be discarded and will NOT be logged."
                )
                rs_yes, rs_no = st.columns(2, gap="small")
                with rs_yes:
                    if st.button(
                        "Confirm Reset",
                        type="primary",
                        width="stretch",
                        key="confirm_reset_timer_btn",
                    ):
                        st.session_state["confirm_reset_timer"] = False
                        timer.reset(new_settings=user_settings)
                        st.rerun()
                with rs_no:
                    if st.button(
                        "Cancel",
                        width="stretch",
                        key="cancel_reset_timer_btn",
                    ):
                        st.session_state["confirm_reset_timer"] = False
                        st.rerun()

    with details_col:
        render_section_header(
            "Subject Selection",
            "Choose a subject for your focus session.",
        )
        if subjects:
            subj_ids = list(subject_map.keys())
            if timer.subject_id not in subject_map:
                if not timer.is_active:
                    timer.subject_id = subj_ids[0]

            default_idx = (
                subj_ids.index(timer.subject_id)
                if timer.subject_id in subject_map
                else 0
            )
            chosen_id = st.selectbox(
                "Active Subject",
                options=subj_ids,
                index=default_idx,
                disabled=timer.is_active,
                format_func=lambda sid: (
                    f"{subject_map[sid].name} (Exam: {subject_map[sid].exam_date})"
                ),
                key="focus_subject_selector",
            )
            if not timer.is_active and chosen_id != timer.subject_id:
                timer.subject_id = chosen_id

            active_subj = subject_map.get(timer.subject_id)
            if active_subj is not None:
                subject_note = (
                    f"{active_subj.name} (Difficulty {active_subj.difficulty}/5)"
                )
                subject_color = active_subj.color
            else:
                subject_note = "Deleted subject"
                subject_color = str(get_theme_tokens()["error"])
        else:
            render_empty_state(
                title="No subjects available",
                description="Add at least one subject before starting a focus session.",
                icon_key="book",
            )
            if st.button(
                "Go to Subjects",
                icon=":material/menu_book:",
                width="stretch",
                key="focus_go_subjects_btn",
            ):
                st.switch_page(PAGE_ROUTES["subjects"])
            subject_note = "No subjects added"
            subject_color = _mode_color(timer.mode)

        st.write("")
        render_section_header(
            "Cycle & Today's Progress",
            "Session cycle progress and logged focus time today.",
        )
        next_brk = timer.next_break_mode()
        next_brk_mins = (
            user_settings.long_break_duration
            if next_brk == TimerMode.LONG_BREAK
            else user_settings.short_break_duration
        )
        cycles_into_round = timer.completed_focus_cycles % user_settings.long_break_interval
        render_info_card(
            title=f"Cycle Progress: {timer.completed_focus_cycles} full session(s)",
            body=(
                f"Active subject: {subject_note} · "
                f"Round progress: {cycles_into_round}/{user_settings.long_break_interval} · "
                f"Next break: {next_brk.display_label} ({next_brk_mins} min)."
            ),
            badge=timer.mode.display_label,
            badge_tone="accent",
            dot_color=subject_color,
        )

        st.write("")
        t1, t2 = st.columns(2, gap="small")
        with t1:
            render_metric_card(
                "Today's Study Time",
                format_duration_hms(today_summary.total_seconds),
                f"{today_summary.session_count} completed session(s)",
            )
        with t2:
            render_metric_card(
                "Daily Goal",
                f"{today_summary.goal_percentage:.0f}%",
                f"Target {user_settings.formatted_daily_availability}",
            )
        st.progress(
            today_summary.capped_progress,
            text=(
                f"Daily Goal Progress: {today_summary.total_minutes:.1f} / "
                f"{today_summary.goal_minutes} min ({today_summary.goal_percentage:.1f}%)"
            ),
        )

        if not has_any_plan and subjects:
            if st.button(
                "Open Schedule to Generate Plan",
                icon=":material/calendar_month:",
                width="stretch",
                key="focus_open_schedule_btn",
            ):
                st.switch_page(PAGE_ROUTES["schedule"])

    st.write("")
    render_section_header(
        "Recent Study Sessions",
        "Most recent focus sessions persisted to SQLite.",
    )
    if recent_sessions:
        for rec in recent_sessions:
            render_session_record_row(
                subject_name=rec.subject_name,
                subject_color=rec.subject_color,
                duration_label=format_duration_hms(rec.session.effective_seconds),
                timestamp_label=_format_local_time(rec.session.start_time),
                completion_type=rec.session.completion_type,
            )
    else:
        render_empty_state(
            title="No study sessions recorded yet",
            description=(
                "Complete a focus session (or finish one early after at least 1 minute) "
                "to see your logged study history here."
            ),
            icon_key="clock",
        )


render()
