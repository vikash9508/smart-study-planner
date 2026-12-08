"""Automated tests for Pomodoro timer engine, SQLite session migrations, and UI."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import pytest
from streamlit.testing.v1 import AppTest

from components.timer_state import TIMER_SESSION_KEY, persist_pending_session
from planner.database import (
    calculate_study_streak,
    create_subject,
    delete_subject,
    get_actual_seconds_for_subject_on_date,
    get_connection,
    get_recent_sessions,
    get_sessions_by_date,
    get_sessions_by_subject,
    get_sessions_in_range,
    get_study_session,
    get_study_session_by_uuid,
    get_study_streak,
    get_today_study_summary,
    get_total_study_minutes,
    get_total_study_seconds,
    get_weekly_study_hours,
    init_db,
    list_study_sessions,
    save_schedule,
    save_settings,
    save_study_session,
    split_session_seconds_by_local_date,
)
from planner.models import (
    DuplicateError,
    NotFoundError,
    PlanEntry,
    StudySession,
    UserSettings,
    ValidationError,
)
from planner.pomodoro import PomodoroTimer, TimerMode, TimerStatus

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class FakeClock:
    """Deterministic injectable monotonic + timezone-aware wall clock."""

    def __init__(self, start_wall: datetime) -> None:
        self.mono = 1000.0
        self.wall = start_wall

    def get_mono(self) -> float:
        return self.mono

    def get_wall(self) -> datetime:
        return self.wall

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += timedelta(seconds=seconds)


def _local_dt(year: int, month: int, day: int, hour: int, minute: int, second: int = 0) -> datetime:
    tz = datetime.now().astimezone().tzinfo
    return datetime(year, month, day, hour, minute, second, tzinfo=tz)


# ---------------------------------------------------------------------------
# Pure-Python PomodoroTimer tests
# ---------------------------------------------------------------------------


def test_timer_initialization_and_start_validation() -> None:
    clock = FakeClock(_local_dt(2026, 12, 8, 9, 0))
    settings = UserSettings(
        focus_duration=30,
        short_break_duration=7,
        long_break_duration=20,
        long_break_interval=3,
    )
    timer = PomodoroTimer.from_settings(
        settings, mono_clock=clock.get_mono, wall_clock=clock.get_wall
    )

    assert timer.status == TimerStatus.IDLE
    assert timer.mode == TimerMode.FOCUS
    assert timer.remaining_seconds() == 1800
    assert timer.formatted_remaining() == "30:00"

    # Focus session requires a valid subject
    with pytest.raises(ValidationError):
        timer.start()

    timer.start(subject_id=1)
    assert timer.status == TimerStatus.RUNNING
    assert timer.session_uuid is not None

    # Repeated Start clicks rejected
    with pytest.raises(ValidationError):
        timer.start(subject_id=1)


def test_countdown_pause_resume_excludes_paused_duration() -> None:
    clock = FakeClock(_local_dt(2026, 12, 8, 9, 0))
    timer = PomodoroTimer.from_settings(
        UserSettings(focus_duration=25),
        mono_clock=clock.get_mono,
        wall_clock=clock.get_wall,
    )
    timer.start(subject_id=1)

    clock.advance(600)  # 10 min active
    assert timer.remaining_seconds() == 900
    assert timer.formatted_remaining() == "15:00"

    timer.pause()
    assert timer.status == TimerStatus.PAUSED
    clock.advance(1200)  # 20 min paused -> must NOT count
    assert timer.remaining_seconds() == 900
    assert timer.elapsed_seconds() == 600.0

    timer.resume()
    assert timer.status == TimerStatus.RUNNING
    clock.advance(899)
    assert timer.remaining_seconds() == 1
    assert timer.reconcile() is False

    clock.advance(1)
    assert timer.reconcile() is True
    assert timer.status == TimerStatus.COMPLETED
    assert timer.remaining_seconds() == 0
    assert timer.completed_focus_cycles == 1
    assert timer.pending_log is not None
    assert timer.pending_log.actual_seconds == 1500
    assert timer.pending_log.completion_type == "completed"


def test_delayed_completion_clamps_to_planned_duration_and_prevents_negatives() -> None:
    start_wall = _local_dt(2026, 12, 8, 10, 0)
    clock = FakeClock(start_wall)
    timer = PomodoroTimer.from_settings(
        UserSettings(focus_duration=25),
        mono_clock=clock.get_mono,
        wall_clock=clock.get_wall,
    )
    timer.start(subject_id=1)

    # Simulate user switching tabs and returning 45 minutes later (20m overshoot)
    clock.advance(45 * 60)
    assert timer.remaining_seconds() == 0
    assert timer.reconcile() is True
    assert timer.pending_log is not None
    assert timer.pending_log.actual_seconds == 25 * 60
    assert timer.pending_log.end_time == start_wall + timedelta(minutes=25)

    # Repeated reconcile calls do not double-count or double-emit
    assert timer.reconcile() is False
    assert timer.completed_focus_cycles == 1


def test_invalid_transitions_and_reset_never_logs() -> None:
    clock = FakeClock(_local_dt(2026, 12, 8, 11, 0))
    timer = PomodoroTimer.from_settings(
        UserSettings(), mono_clock=clock.get_mono, wall_clock=clock.get_wall
    )

    with pytest.raises(ValidationError):
        timer.pause()
    with pytest.raises(ValidationError):
        timer.resume()
    with pytest.raises(ValidationError):
        timer.finish_early()
    with pytest.raises(ValidationError):
        timer.skip_break()

    timer.start(subject_id=1)
    clock.advance(300)
    with pytest.raises(ValidationError):
        timer.configure_idle(mode=TimerMode.SHORT_BREAK)

    timer.reset()
    assert timer.status == TimerStatus.IDLE
    assert timer.pending_log is None
    assert timer.completed_focus_cycles == 0
    assert timer.remaining_seconds() == 25 * 60


def test_short_and_long_break_transitions_and_skip_break() -> None:
    clock = FakeClock(_local_dt(2026, 12, 8, 12, 0))
    settings = UserSettings(
        focus_duration=10,
        short_break_duration=3,
        long_break_duration=12,
        long_break_interval=2,
    )
    timer = PomodoroTimer.from_settings(
        settings, mono_clock=clock.get_mono, wall_clock=clock.get_wall
    )

    # Cycle 1 -> Short Break
    timer.start(subject_id=1)
    clock.advance(10 * 60)
    assert timer.reconcile() is True
    assert timer.completed_focus_cycles == 1
    assert timer.next_break_mode() == TimerMode.SHORT_BREAK
    timer.mark_logged()

    next_m = timer.prepare_next_session(subject_id=1)
    assert next_m == TimerMode.SHORT_BREAK
    assert timer.status == TimerStatus.IDLE  # Never auto-starts!
    assert timer.remaining_seconds() == 3 * 60

    # Break does not require subject and does not produce pending_log
    timer.start()
    clock.advance(3 * 60)
    assert timer.reconcile() is True
    assert timer.pending_log is None
    assert timer.suggested_next_mode() == TimerMode.FOCUS

    # Cycle 2 -> Long Break
    timer.prepare_next_session(subject_id=1)
    timer.start(subject_id=1)
    clock.advance(10 * 60)
    assert timer.reconcile() is True
    assert timer.completed_focus_cycles == 2
    assert timer.next_break_mode() == TimerMode.LONG_BREAK
    timer.mark_logged()

    timer.prepare_next_session(subject_id=1)
    assert timer.mode == TimerMode.LONG_BREAK
    assert timer.remaining_seconds() == 12 * 60

    # Skip break returns to FOCUS without logging
    timer.start()
    timer.skip_break()
    assert timer.mode == TimerMode.FOCUS
    assert timer.status == TimerStatus.IDLE
    assert timer.pending_log is None


def test_early_finish_policy_and_partial_block_override() -> None:
    clock = FakeClock(_local_dt(2026, 12, 8, 14, 0))
    timer = PomodoroTimer.from_settings(
        UserSettings(focus_duration=25),
        mono_clock=clock.get_mono,
        wall_clock=clock.get_wall,
    )

    # Under 60 seconds -> not logged, cycle counter stays 0
    timer.start(subject_id=1)
    clock.advance(45)
    assert timer.finish_early() is None
    assert timer.status == TimerStatus.IDLE
    assert timer.completed_focus_cycles == 0

    # Partial 15-minute scheduled block, finished early at 5m 10s (310s)
    timer.start(subject_id=1, planned_minutes_override=15, planned_study_date="2026-12-08")
    assert timer.planned_seconds == 15 * 60
    clock.advance(310)
    payload = timer.finish_early()
    assert payload is not None
    assert payload.actual_seconds == 310
    assert payload.planned_duration_seconds == 900
    assert payload.completion_type == "finished_early"
    assert payload.planned_date == "2026-12-08"
    assert timer.completed_focus_cycles == 0  # Early finish does NOT advance full cycles


def test_settings_change_during_active_session_preserves_snapshot() -> None:
    clock = FakeClock(_local_dt(2026, 12, 8, 15, 0))
    initial = UserSettings(focus_duration=25, short_break_duration=5)
    timer = PomodoroTimer.from_settings(
        initial, mono_clock=clock.get_mono, wall_clock=clock.get_wall
    )
    timer.start(subject_id=1)
    clock.advance(300)

    updated_settings = UserSettings(focus_duration=50, short_break_duration=10)
    timer.sync_idle_config(updated_settings)  # Active timer ignores change
    assert timer.planned_seconds == 25 * 60
    assert timer.remaining_seconds() == 20 * 60

    clock.advance(1200)
    assert timer.reconcile() is True
    timer.prepare_next_session(new_settings=updated_settings, subject_id=1)
    assert timer.mode == TimerMode.SHORT_BREAK
    assert timer.remaining_seconds() == 10 * 60


# ---------------------------------------------------------------------------
# SQLite migration, duplicate prevention, midnight split, streak, aggregations
# ---------------------------------------------------------------------------


def test_legacy_sessions_table_migration_preserves_records(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    # Create legacy Phase 1-4 database schema with only 4 columns in sessions
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.executescript(
        """
        CREATE TABLE subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            exam_date TEXT NOT NULL,
            difficulty INTEGER NOT NULL CHECK (difficulty BETWEEN 1 AND 5),
            color TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject_id INTEGER NOT NULL,
            start_time TEXT NOT NULL,
            duration_minutes INTEGER NOT NULL CHECK (duration_minutes > 0),
            FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE
        );
        INSERT INTO subjects (name, exam_date, difficulty, color, created_at, updated_at)
        VALUES ('Legacy Math', '2026-12-20', 4, '#4F46E5', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z');
        INSERT INTO sessions (subject_id, start_time, duration_minutes)
        VALUES (1, '2026-12-07T10:00:00+00:00', 25);
        """
    )
    conn.commit()
    conn.close()

    # Running init_db migrates safely without losing legacy row
    init_db(db_path)
    init_db(db_path)  # Idempotent repeat

    with get_connection(db_path) as check_conn:
        cols = {
            r["name"]
            for r in check_conn.execute("PRAGMA table_info(sessions);").fetchall()
        }
    assert {
        "session_uuid",
        "end_time",
        "actual_seconds",
        "planned_duration_seconds",
        "completion_type",
        "planned_date",
    }.issubset(cols)

    all_sessions = list_study_sessions(db_path=db_path)
    assert len(all_sessions) == 1
    assert all_sessions[0].effective_seconds == 25 * 60
    assert get_total_study_minutes(db_path=db_path) == 25.0


def test_session_logging_uuid_uniqueness_and_queries(tmp_path: Path) -> None:
    db_path = tmp_path / "sessions.db"
    init_db(db_path)
    today = date.today()
    s1 = create_subject("Algorithms", today + timedelta(days=10), 5, "#4F46E5", db_path=db_path)
    s2 = create_subject("History", today + timedelta(days=12), 2, "#F59E0B", db_path=db_path)

    start_dt = _local_dt(today.year, today.month, today.day, 9, 0)
    sess = StudySession(
        id=None,
        subject_id=s1.id,
        start_time=start_dt.isoformat(),
        duration_minutes=25,
        end_time=(start_dt + timedelta(minutes=25)).isoformat(),
        actual_seconds=1500,
        planned_duration_seconds=1500,
        completion_type="completed",
        planned_date=today.isoformat(),
        session_uuid="uuid-abc-123",
    )
    saved = save_study_session(sess, db_path=db_path)
    assert saved.id is not None
    assert get_study_session(saved.id, db_path=db_path) == saved
    assert get_study_session_by_uuid("uuid-abc-123", db_path=db_path) == saved

    # Explicit duplicate raises DuplicateError; idempotent mode returns existing without duplicating
    with pytest.raises(DuplicateError):
        save_study_session(sess, db_path=db_path)
    same = save_study_session(sess, ignore_duplicate_uuid=True, db_path=db_path)
    assert same.id == saved.id
    assert len(list_study_sessions(db_path=db_path)) == 1

    # Add an early-finished session for s2 (150 seconds)
    sess2 = StudySession(
        id=None,
        subject_id=s2.id,
        start_time=(start_dt + timedelta(hours=1)).isoformat(),
        duration_minutes=2,
        end_time=(start_dt + timedelta(hours=1, seconds=150)).isoformat(),
        actual_seconds=150,
        planned_duration_seconds=1500,
        completion_type="finished_early",
        session_uuid="uuid-def-456",
    )
    save_study_session(sess2, db_path=db_path)

    assert get_total_study_seconds(db_path=db_path) == 1650
    assert get_total_study_minutes(db_path=db_path) == 27.5
    assert len(get_sessions_by_subject(s1.id, db_path=db_path)) == 1
    assert len(get_sessions_by_date(today, db_path=db_path)) == 2
    assert len(get_sessions_in_range(today, today, db_path=db_path)) == 2
    assert get_actual_seconds_for_subject_on_date(s1.id, today, db_path=db_path) == 1500
    assert len(get_recent_sessions(limit=5, db_path=db_path)) == 2

    # Today's summary: only full completed sessions increment session_count
    save_settings(UserSettings(daily_study_minutes=15), db_path=db_path)  # 15m goal -> >100% overachievement
    summary = get_today_study_summary(reference_date=today, db_path=db_path)
    assert summary.total_seconds == 1650
    assert summary.session_count == 1
    assert summary.goal_percentage > 100.0
    assert summary.capped_progress == 1.0

    labels, hours = get_weekly_study_hours(reference_date=today, db_path=db_path)
    assert len(labels) == 7
    assert hours[today.weekday()] == round(1650 / 3600.0, 2)


def test_midnight_splitting_and_timezone_consistency() -> None:
    tz = datetime.now().astimezone().tzinfo
    # 30-minute session starting 23:45 on Dec 8 -> 15 min on Dec 8, 15 min on Dec 9
    start_dt = datetime(2026, 12, 8, 23, 45, 0, tzinfo=tz)
    end_dt = datetime(2026, 12, 9, 0, 15, 0, tzinfo=tz)
    sess = StudySession(
        id=None,
        subject_id=1,
        start_time=start_dt.isoformat(),
        duration_minutes=30,
        end_time=end_dt.isoformat(),
        actual_seconds=1800,
    )
    split = split_session_seconds_by_local_date(sess, local_tz=tz)
    assert split == {"2026-12-08": 900, "2026-12-09": 900}
    assert sum(split.values()) == 1800


def test_study_streak_policy_with_yesterday_and_days_off(tmp_path: Path) -> None:
    today = date(2026, 12, 8)  # Tuesday
    # Yesterday active before today's first session -> streak = 2 (Sun + Mon)
    assert calculate_study_streak(
        {date(2026, 12, 6), date(2026, 12, 7)},
        reference_date=today,
    ) == 2

    # Today active + Sunday active with Monday configured as Day Off -> streak bridges Mon (count = 2)
    assert calculate_study_streak(
        {date(2026, 12, 6), date(2026, 12, 8)},
        reference_date=today,
        weekly_days_off=["Monday"],
    ) == 2

    # Unscheduled gap breaks streak
    assert calculate_study_streak(
        {date(2026, 12, 5), date(2026, 12, 8)},
        reference_date=today,
        weekly_days_off=[],
    ) == 1

    # Integration check via DB
    db_path = tmp_path / "streak.db"
    init_db(db_path)
    s = create_subject("Bio", date.today() + timedelta(days=5), 3, "#10B981", db_path=db_path)
    now_dt = datetime.now().astimezone()
    save_study_session(
        StudySession(
            id=None,
            subject_id=s.id,
            start_time=(now_dt - timedelta(days=1)).isoformat(),
            duration_minutes=25,
            actual_seconds=1500,
        ),
        db_path=db_path,
    )
    assert get_study_streak(db_path=db_path) == 1


def test_deleted_subject_and_logging_retry_behavior(tmp_path: Path) -> None:
    db_path = tmp_path / "deleted.db"
    init_db(db_path)
    s1 = create_subject("Temp Subject", date.today() + timedelta(days=5), 3, "#4F46E5", db_path=db_path)

    clock = FakeClock(_local_dt(2026, 12, 8, 16, 0))
    timer = PomodoroTimer.from_settings(
        UserSettings(focus_duration=10),
        mono_clock=clock.get_mono,
        wall_clock=clock.get_wall,
    )
    timer.start(subject_id=s1.id)
    clock.advance(10 * 60)
    assert timer.reconcile() is True

    # Delete the subject before persistence occurs
    delete_subject(s1.id, db_path=db_path)
    with pytest.raises(NotFoundError):
        save_study_session(
            StudySession(
                id=None,
                subject_id=timer.pending_log.subject_id,
                start_time=timer.pending_log.start_time.isoformat(),
                duration_minutes=10,
                actual_seconds=600,
                session_uuid=timer.pending_log.session_uuid,
            ),
            db_path=db_path,
        )
    # Pending log remains untouched until explicitly handled
    assert timer.pending_log is not None


# ---------------------------------------------------------------------------
# Streamlit AppTest UI & Navigation Integration Tests
# ---------------------------------------------------------------------------


def test_streamlit_focus_zone_controls_and_navigation_continuity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "ui_focus.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))
    init_db(db_path)

    subj = create_subject("Physics", date.today() + timedelta(days=6), 4, "#4F46E5", db_path=db_path)

    at = AppTest.from_file(str(PROJECT_ROOT / "app.py"))
    at.run()
    at.switch_page("pages/focus_zone.py")
    at.run()
    assert not at.exception

    # Start timer on Focus Zone
    at.button(key="timer_start_btn").click()
    at.run()
    assert not at.exception
    active_timer = at.session_state[TIMER_SESSION_KEY]
    assert active_timer.status == TimerStatus.RUNNING
    assert active_timer.subject_id == subj.id

    # Navigate to Dashboard and back -> timer remains RUNNING without resetting
    at.switch_page("pages/dashboard.py")
    at.run()
    assert not at.exception
    assert at.session_state[TIMER_SESSION_KEY].status == TimerStatus.RUNNING

    at.switch_page("pages/focus_zone.py")
    at.run()
    assert not at.exception
    assert at.session_state[TIMER_SESSION_KEY].status == TimerStatus.RUNNING

    # Pause and Reset confirmation
    at.button(key="timer_pause_btn").click()
    at.run()
    assert at.session_state[TIMER_SESSION_KEY].status == TimerStatus.PAUSED

    at.button(key="timer_reset_paused_btn").click()
    at.run()
    at.button(key="confirm_reset_timer_btn").click()
    at.run()
    assert at.session_state[TIMER_SESSION_KEY].status == TimerStatus.IDLE

    # Short Break -> Start -> Skip Break must transition back to Focus without widget error
    at.segmented_control(key="focus_mode_control").set_value("Short Break")
    at.run()
    assert at.session_state[TIMER_SESSION_KEY].mode == TimerMode.SHORT_BREAK
    at.button(key="timer_start_btn").click()
    at.run()
    assert at.session_state[TIMER_SESSION_KEY].status == TimerStatus.RUNNING
    at.button(key="timer_skip_break_running_btn").click()
    at.run()
    assert not at.exception
    assert at.session_state[TIMER_SESSION_KEY].mode == TimerMode.FOCUS
    assert at.session_state[TIMER_SESSION_KEY].status == TimerStatus.IDLE


def test_streamlit_schedule_to_focus_zone_and_dashboard_stats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "ui_sched_focus.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))
    init_db(db_path)

    today = date.today()
    subj = create_subject("Chemistry", today + timedelta(days=4), 4, "#10B981", db_path=db_path)
    save_schedule(
        [PlanEntry(id=None, subject_id=subj.id, date=today.isoformat(), planned_minutes=25)],
        start_date=today,
        db_path=db_path,
    )

    at = AppTest.from_file(str(PROJECT_ROOT / "app.py"))
    at.run()
    at.switch_page("pages/schedule.py")
    at.run()
    assert not at.exception

    # Click Start Focus on today's scheduled entry -> navigates to Focus Zone in IDLE (never auto-starts!)
    at.button(key=f"sched_start_focus_{today.isoformat()}_{subj.id}").click()
    at.run()
    assert not at.exception
    loaded_timer = at.session_state[TIMER_SESSION_KEY]
    assert loaded_timer.status == TimerStatus.IDLE
    assert loaded_timer.subject_id == subj.id
    assert loaded_timer.planned_seconds == 25 * 60

    # Log a real completed session and verify Dashboard metrics update
    now_dt = datetime.now().astimezone()
    save_study_session(
        StudySession(
            id=None,
            subject_id=subj.id,
            start_time=(now_dt - timedelta(minutes=30)).isoformat(),
            end_time=now_dt.isoformat(),
            duration_minutes=30,
            actual_seconds=1800,
            completion_type="completed",
            session_uuid="dash-check-uuid-1",
        ),
        db_path=db_path,
    )
    at.switch_page("pages/dashboard.py")
    at.run()
    assert not at.exception
    dash_md = "\n".join(el.value for el in at.markdown)
    assert "0.5 hrs" in dash_md
    assert "1 day" in dash_md
    assert "Chemistry" in dash_md
