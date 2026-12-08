"""Shared Streamlit session-state integration for the active Pomodoro timer."""

from __future__ import annotations

from pathlib import Path
import streamlit as st

from planner.database import (
    get_settings,
    get_subject,
    save_study_session,
)
from planner.models import NotFoundError, PlannerError, StudySession
from planner.pomodoro import PomodoroTimer, TimerMode

TIMER_SESSION_KEY = "pomodoro_timer"


def format_duration_hms(total_seconds: int) -> str:
    """Format a second count cleanly as 'Xh Ym' or 'Xm Ys'."""
    secs = max(0, int(total_seconds))
    hours, rem = divmod(secs, 3600)
    mins, sec = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m"
    if mins > 0:
        return f"{mins}m {sec:02d}s" if sec > 0 else f"{mins}m"
    return f"{sec}s"


def get_or_init_timer(db_path: Path | str) -> PomodoroTimer:
    """Retrieve the session-scoped PomodoroTimer or initialize from settings."""
    user_settings = get_settings(db_path=db_path)
    timer = st.session_state.get(TIMER_SESSION_KEY)
    if not isinstance(timer, PomodoroTimer):
        timer = PomodoroTimer.from_settings(user_settings)
        st.session_state[TIMER_SESSION_KEY] = timer
    else:
        timer.sync_idle_config(user_settings)
    return timer


def persist_pending_session(
    timer: PomodoroTimer,
    db_path: Path | str,
) -> tuple[bool, str | None, str | None]:
    """Persist ``timer.pending_log`` to SQLite idempotently.

    Returns ``(saved, success_message, error_message)``. Retains ``pending_log``
    on transient database errors so the user can retry safely.
    """
    payload = timer.pending_log
    if payload is None:
        return False, None, None

    session = StudySession(
        id=None,
        subject_id=payload.subject_id,
        start_time=payload.start_time.isoformat(),
        duration_minutes=payload.duration_minutes,
        end_time=payload.end_time.isoformat(),
        actual_seconds=payload.actual_seconds,
        planned_duration_seconds=payload.planned_duration_seconds,
        completion_type=payload.completion_type,
        planned_date=payload.planned_date,
        session_uuid=payload.session_uuid,
    )

    try:
        save_study_session(session, ignore_duplicate_uuid=True, db_path=db_path)
    except NotFoundError:
        st.session_state["timer_deleted_subject_error"] = (
            "The subject for this completed focus session was deleted before logging. "
            "Smart Study Planner will not assign this session to another subject."
        )
        return False, None, st.session_state["timer_deleted_subject_error"]
    except PlannerError as exc:
        err = f"Could not save focus session (retained for retry): {exc}"
        st.session_state["timer_log_error"] = err
        return False, None, err

    timer.mark_logged()
    st.session_state.pop("timer_log_error", None)
    st.session_state.pop("timer_deleted_subject_error", None)

    dur_label = format_duration_hms(payload.actual_seconds)
    kind = "Focus session completed" if payload.completion_type == "completed" else "Focus session finished early"
    notice = f"{kind} and logged ({dur_label})."
    return True, notice, None


def reconcile_timer_state(db_path: Path | str) -> PomodoroTimer:
    """Reconcile timer completion across any page and persist pending logs."""
    timer = get_or_init_timer(db_path)

    # Check if the subject of an active focus timer was deleted elsewhere
    if timer.is_active and timer.mode == TimerMode.FOCUS and timer.subject_id is not None:
        if get_subject(timer.subject_id, db_path=db_path) is None:
            st.session_state["timer_missing_subject"] = True
        else:
            st.session_state.pop("timer_missing_subject", None)

    just_completed = timer.reconcile()

    if timer.pending_log is not None:
        saved, notice, err = persist_pending_session(timer, db_path)
        if saved and notice:
            st.session_state["timer_completion_notice"] = notice
            st.session_state["timer_should_toast"] = notice
        elif err:
            st.session_state["timer_log_error"] = err
    elif just_completed and timer.mode in {TimerMode.SHORT_BREAK, TimerMode.LONG_BREAK}:
        notice = f"{timer.mode.display_label} completed! Ready for your next focus session."
        st.session_state["timer_completion_notice"] = notice
        st.session_state["timer_should_toast"] = notice

    return timer
