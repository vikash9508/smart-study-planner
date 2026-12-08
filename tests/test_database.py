"""Automated tests for SQLite database, models, CRUD, and Streamlit UI integration."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import sqlite3
import pytest
from streamlit.testing.v1 import AppTest

from planner.database import (
    count_subjects,
    create_subject,
    create_topic,
    create_topics_bulk,
    delete_subject,
    delete_topic,
    get_connection,
    get_settings,
    get_subject,
    get_syllabus_completion,
    get_upcoming_exams,
    init_db,
    list_subjects,
    list_topics,
    rename_topic,
    reset_settings,
    save_settings,
    search_subjects,
    set_topic_completed,
    update_subject,
)
from planner.models import (
    DuplicateError,
    NotFoundError,
    PlanEntry,
    StudySession,
    UserSettings,
    ValidationError,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _future(days: int = 10) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def _past(days: int = 5) -> str:
    return (date.today() - timedelta(days=days)).isoformat()


# ---------------------------------------------------------------------------
# Schema, idempotency, foreign keys, and cascade deletion
# ---------------------------------------------------------------------------


def test_database_initialization_creates_expected_tables_and_indexes(tmp_path: Path) -> None:
    db_path = tmp_path / "planner.db"
    init_db(db_path)
    assert db_path.is_file()

    with get_connection(db_path) as conn:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table';"
            ).fetchall()
        }
        indexes = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index';"
            ).fetchall()
        }

    assert {"subjects", "topics", "plan", "sessions", "settings"}.issubset(tables)
    assert {
        "idx_subjects_name_lower",
        "idx_subjects_exam_date",
        "idx_topics_subject_id",
        "idx_plan_subject_id",
        "idx_plan_date",
        "idx_sessions_subject_id",
    }.issubset(indexes)


def test_repeated_init_db_preserves_existing_data(tmp_path: Path) -> None:
    db_path = tmp_path / "planner.db"
    init_db(db_path)

    subj = create_subject("Calculus", _future(12), 4, "#4F46E5", db_path=db_path)
    save_settings(UserSettings(daily_study_minutes=300), db_path=db_path)

    # Re-initializing must be idempotent and non-destructive
    init_db(db_path)
    init_db(db_path)

    fetched = get_subject(subj.id, db_path=db_path)
    assert fetched is not None
    assert fetched.name == "Calculus"
    assert get_settings(db_path=db_path).daily_study_minutes == 300


def test_foreign_key_enforcement_blocks_orphan_records(tmp_path: Path) -> None:
    db_path = tmp_path / "planner.db"
    init_db(db_path)

    with get_connection(db_path) as conn:
        fk_state = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        assert fk_state == 1
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO topics (subject_id, name, is_completed, created_at) VALUES (999, 'Orphan', 0, '2026-01-01T00:00:00Z');"
            )


def test_cascade_deletion_removes_topics_plans_and_sessions(tmp_path: Path) -> None:
    db_path = tmp_path / "planner.db"
    init_db(db_path)

    subj = create_subject(
        "Physics",
        _future(20),
        5,
        "#10B981",
        initial_topics=["Kinematics", "Optics"],
        db_path=db_path,
    )
    with get_connection(db_path) as conn:
        conn.execute(
            "INSERT INTO plan (subject_id, date, planned_minutes) VALUES (?, ?, 90);",
            (subj.id, _future(1)),
        )
        conn.execute(
            "INSERT INTO sessions (subject_id, start_time, duration_minutes) VALUES (?, '2026-12-08T10:00:00', 25);",
            (subj.id,),
        )

    assert delete_subject(subj.id, db_path=db_path) is True
    assert get_subject(subj.id, db_path=db_path) is None

    with get_connection(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM topics;").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM plan;").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM sessions;").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# Subject CRUD, validation, search, and upcoming exam ordering
# ---------------------------------------------------------------------------


def test_subject_crud_lifecycle_and_independent_connections(tmp_path: Path) -> None:
    db_path = tmp_path / "planner.db"
    init_db(db_path)

    created = create_subject("  Linear   Algebra ", _future(15), 4, "#4f46e5", db_path=db_path)
    assert created.id is not None
    assert created.name == "Linear Algebra"
    assert created.color == "#4F46E5"
    assert count_subjects(db_path=db_path) == 1

    fetched = get_subject(created.id, db_path=db_path)
    assert fetched is not None
    assert fetched.difficulty == 4

    updated = update_subject(
        created.id,
        "Applied Linear Algebra",
        _future(25),
        5,
        "#0EA5E9",
        db_path=db_path,
    )
    assert updated.name == "Applied Linear Algebra"
    assert updated.difficulty == 5
    assert updated.color == "#0EA5E9"

    assert delete_subject(created.id, db_path=db_path) is True
    assert count_subjects(db_path=db_path) == 0


def test_duplicate_subject_prevention_case_insensitive(tmp_path: Path) -> None:
    db_path = tmp_path / "planner.db"
    init_db(db_path)

    create_subject("Organic Chemistry", _future(10), 4, "#10B981", db_path=db_path)
    with pytest.raises(DuplicateError):
        create_subject("organic chemistry", _future(12), 3, "#4F46E5", db_path=db_path)


@pytest.mark.parametrize("bad_difficulty", [0, 6, -1, True])
def test_invalid_difficulty_rejected(tmp_path: Path, bad_difficulty) -> None:
    db_path = tmp_path / "planner.db"
    init_db(db_path)

    with pytest.raises(ValidationError):
        create_subject("Biology", _future(10), bad_difficulty, "#4F46E5", db_path=db_path)


def test_invalid_exam_date_and_passed_exam_accessibility(tmp_path: Path) -> None:
    db_path = tmp_path / "planner.db"
    init_db(db_path)

    with pytest.raises(ValidationError):
        create_subject("History", _past(2), 2, "#F59E0B", db_path=db_path)

    with pytest.raises(ValidationError):
        create_subject("History", "2026-99-99", 2, "#F59E0B", db_path=db_path)

    with pytest.raises(ValidationError):
        create_subject("   ", _future(5), 2, "#F59E0B", db_path=db_path)

    with pytest.raises(ValidationError):
        create_subject("History", _future(5), 2, "#123456", db_path=db_path)

    # Simulate an existing subject whose exam has since passed
    subj = create_subject("History", _future(5), 2, "#F59E0B", db_path=db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            "UPDATE subjects SET exam_date = ? WHERE id = ?;",
            (_past(3), subj.id),
        )

    passed_subj = get_subject(subj.id, db_path=db_path)
    assert passed_subj is not None
    assert passed_subj.is_exam_passed is True

    # Updating name/difficulty while keeping existing passed date is allowed
    edited = update_subject(
        subj.id,
        "Modern History",
        passed_subj.exam_date,
        3,
        "#F59E0B",
        db_path=db_path,
    )
    assert edited.name == "Modern History"

    # Changing exam_date to a new past date is rejected
    with pytest.raises(ValidationError):
        update_subject(
            subj.id,
            "Modern History",
            _past(10),
            3,
            "#F59E0B",
            db_path=db_path,
        )


def test_search_and_upcoming_exam_ordering(tmp_path: Path) -> None:
    db_path = tmp_path / "planner.db"
    init_db(db_path)

    create_subject("Algorithms", _future(20), 5, "#4F46E5", db_path=db_path)
    create_subject("Algebra", _future(5), 3, "#10B981", db_path=db_path)
    create_subject("Databases", _future(10), 4, "#0EA5E9", db_path=db_path)

    matches = search_subjects("alg", db_path=db_path)
    assert [s.name for s in matches] == ["Algebra", "Algorithms"]

    upcoming = get_upcoming_exams(db_path=db_path)
    assert [s.name for s in upcoming] == ["Algebra", "Databases", "Algorithms"]


# ---------------------------------------------------------------------------
# Topics CRUD and syllabus completion
# ---------------------------------------------------------------------------


def test_topic_crud_duplicate_prevention_and_completion(tmp_path: Path) -> None:
    db_path = tmp_path / "planner.db"
    init_db(db_path)

    s1 = create_subject("Calculus", _future(14), 4, "#4F46E5", db_path=db_path)
    s2 = create_subject("Physics", _future(18), 4, "#10B981", db_path=db_path)

    # Empty topics yield None completion percentage
    assert get_syllabus_completion(s1.id, db_path=db_path) == (0, 0, None)

    t1 = create_topic(s1.id, "Limits", db_path=db_path)
    bulk = create_topics_bulk(s1.id, ["Derivatives", "", "Integrals"], db_path=db_path)
    assert len(bulk) == 2

    # Same topic name in another subject is allowed
    create_topic(s2.id, "Limits", db_path=db_path)

    # Duplicate within same subject is rejected (case-insensitive)
    with pytest.raises(DuplicateError):
        create_topic(s1.id, "limits", db_path=db_path)

    # Toggle completion and check percentage (2 / 3 -> 66.7%)
    set_topic_completed(t1.id, True, db_path=db_path)
    set_topic_completed(bulk[0].id, True, db_path=db_path)
    assert get_syllabus_completion(s1.id, db_path=db_path) == (2, 3, 66.7)

    # Rename topic and verify duplicate rename rejection
    renamed = rename_topic(bulk[1].id, "Definite Integrals", db_path=db_path)
    assert renamed.name == "Definite Integrals"
    with pytest.raises(DuplicateError):
        rename_topic(bulk[1].id, "LIMITS", db_path=db_path)

    # Delete one topic -> 2 / 2 -> 100.0%
    assert delete_topic(bulk[1].id, db_path=db_path) is True
    assert get_syllabus_completion(s1.id, db_path=db_path) == (2, 2, 100.0)
    assert len(list_topics(s1.id, db_path=db_path)) == 2


def test_topic_for_missing_subject_raises_not_found(tmp_path: Path) -> None:
    db_path = tmp_path / "planner.db"
    init_db(db_path)

    with pytest.raises(NotFoundError):
        create_topic(42, "Missing", db_path=db_path)


# ---------------------------------------------------------------------------
# Settings persistence & model validation
# ---------------------------------------------------------------------------


def test_settings_defaults_persistence_and_reset(tmp_path: Path) -> None:
    db_path = tmp_path / "planner.db"
    init_db(db_path)

    defaults = get_settings(db_path=db_path)
    assert defaults.daily_study_minutes == 240
    assert defaults.weekly_days_off == []
    assert defaults.focus_duration == 25
    assert defaults.short_break_duration == 5
    assert defaults.long_break_duration == 15
    assert defaults.long_break_interval == 4
    assert defaults.preferred_start_time == "18:00"

    custom = UserSettings(
        daily_study_minutes=330,
        weekly_days_off=["Saturday", "Sunday"],
        focus_duration=50,
        short_break_duration=10,
        long_break_duration=20,
        long_break_interval=3,
        preferred_start_time="08:30",
    )
    save_settings(custom, db_path=db_path)

    reloaded = get_settings(db_path=db_path)
    assert reloaded == custom
    assert reloaded.formatted_daily_availability == "5h 30m"

    reset_val = reset_settings(db_path=db_path)
    assert reset_val == UserSettings()
    assert get_settings(db_path=db_path) == UserSettings()


@pytest.mark.parametrize(
    "bad_settings",
    [
        UserSettings(daily_study_minutes=10),
        UserSettings(daily_study_minutes=1000),
        UserSettings(weekly_days_off=["Funday"]),
        UserSettings(focus_duration=5),
        UserSettings(short_break_duration=45),
        UserSettings(long_break_duration=2),
        UserSettings(long_break_interval=1),
        UserSettings(preferred_start_time="25:99"),
    ],
)
def test_settings_validation_rejects_invalid_values(
    tmp_path: Path, bad_settings: UserSettings
) -> None:
    db_path = tmp_path / "planner.db"
    init_db(db_path)

    with pytest.raises(ValidationError):
        save_settings(bad_settings, db_path=db_path)


def test_plan_and_session_model_validation() -> None:
    entry = PlanEntry(id=None, subject_id=1, date="2026-12-10", planned_minutes=60)
    assert entry.planned_minutes == 60
    with pytest.raises(ValidationError):
        PlanEntry(id=None, subject_id=1, date="2026-12-10", planned_minutes=-5)

    sess = StudySession(
        id=None,
        subject_id=1,
        start_time="2026-12-08T09:00:00",
        duration_minutes=25,
    )
    assert sess.duration_minutes == 25
    with pytest.raises(ValidationError):
        StudySession(
            id=None,
            subject_id=1,
            start_time="2026-12-08T09:00:00",
            duration_minutes=0,
        )


# ---------------------------------------------------------------------------
# Streamlit AppTest UI workflows (isolated temporary DB)
# ---------------------------------------------------------------------------


def test_streamlit_subjects_create_edit_topic_and_delete_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "ui_subjects.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))

    at = AppTest.from_file(str(PROJECT_ROOT / "pages" / "subjects.py"))
    at.run()
    assert not at.exception

    # Open Add Subject panel and submit a new subject with 2 initial topics
    at.button(key="subjects_add_btn").click()
    at.run()
    assert not at.exception

    at.text_input(key="add_subject_name").set_value("Data Structures")
    at.text_area(key="add_subject_topics").set_value("Trees\nGraphs")
    at.form_submit_button[0].click()
    at.run()
    assert not at.exception

    subjects = list_subjects(db_path=db_path)
    assert len(subjects) == 1
    assert subjects[0].name == "Data Structures"
    assert subjects[0].total_topics == 2

    # Open Topics panel and mark first topic completed
    subj_id = subjects[0].id
    at.button(key=f"topics_btn_{subj_id}").click()
    at.run()
    assert not at.exception

    topics = list_topics(subj_id, db_path=db_path)
    at.checkbox(key=f"topic_chk_{topics[0].id}").check()
    at.run()
    assert not at.exception
    assert get_syllabus_completion(subj_id, db_path=db_path) == (1, 2, 50.0)


def test_streamlit_settings_persistence_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "ui_settings.db"
    monkeypatch.setenv("SSP_DB_PATH", str(db_path))

    at = AppTest.from_file(str(PROJECT_ROOT / "pages" / "settings.py"))
    at.run()
    assert not at.exception

    at.number_input(key="settings_avail_hours_0").set_value(5)
    at.number_input(key="settings_avail_mins_0").set_value(30)
    at.number_input(key="settings_pomo_focus_0").set_value(45)
    at.form_submit_button[0].click()
    at.run()
    assert not at.exception

    saved = get_settings(db_path=db_path)
    assert saved.daily_study_minutes == 330
    assert saved.focus_duration == 45

    # Reset to Defaults immediately re-syncs widget inputs via form version bump
    at.form_submit_button[1].click()
    at.run()
    assert not at.exception
    at.button(key="confirm_reset_settings_btn").click()
    at.run()
    assert not at.exception
    assert at.number_input(key="settings_avail_hours_1").value == 4
    assert at.number_input(key="settings_avail_mins_1").value == 0
    assert at.number_input(key="settings_pomo_focus_1").value == 25

    # Save again and verify fresh AppTest instance loads persisted SQLite values
    at.number_input(key="settings_avail_hours_1").set_value(5)
    at.number_input(key="settings_avail_mins_1").set_value(30)
    at.number_input(key="settings_pomo_focus_1").set_value(45)
    at.form_submit_button[0].click()
    at.run()
    assert not at.exception

    at_restarted = AppTest.from_file(str(PROJECT_ROOT / "pages" / "settings.py"))
    at_restarted.run()
    assert not at_restarted.exception
    assert at_restarted.number_input(key="settings_avail_hours_0").value == 5
    assert at_restarted.number_input(key="settings_avail_mins_0").value == 30
    assert at_restarted.number_input(key="settings_pomo_focus_0").value == 45
