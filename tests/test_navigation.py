"""Multipage navigation and page-rendering tests using Streamlit AppTest."""

from pathlib import Path
import pytest
from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent

PAGES = [
    ("pages/dashboard.py", "Welcome back"),
    ("pages/subjects.py", "No subjects added yet"),
    ("pages/schedule.py", "No study blocks scheduled for this date"),
    ("pages/focus_zone.py", "25:00"),
    ("pages/progress.py", "Overview Metrics"),
    ("pages/settings.py", "Study Availability"),
]


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure navigation tests always run against an isolated temporary SQLite DB."""
    monkeypatch.setenv("SSP_DB_PATH", str(tmp_path / "nav_planner.db"))


@pytest.mark.parametrize(("page_path", "expected_text"), PAGES)
def test_each_page_renders_directly_without_errors(
    page_path: str, expected_text: str
) -> None:
    """Verify every page script renders standalone via AppTest without exceptions."""
    app_test = AppTest.from_file(str(PROJECT_ROOT / page_path))
    app_test.run()

    assert not app_test.exception
    markdown_text = "\n".join(element.value for element in app_test.markdown)
    assert expected_text in markdown_text


@pytest.mark.parametrize(("page_path", "expected_text"), PAGES)
def test_switch_page_navigation_via_app_entrypoint(
    page_path: str, expected_text: str
) -> None:
    """Verify switching to each registered st.Page via app.py succeeds without exceptions."""
    app_test = AppTest.from_file(str(PROJECT_ROOT / "app.py"))
    app_test.run()
    assert not app_test.exception

    app_test.switch_page(page_path)
    app_test.run()

    assert not app_test.exception
    markdown_text = "\n".join(element.value for element in app_test.markdown)
    assert expected_text in markdown_text


@pytest.mark.parametrize(
    ("button_key", "expected_text"),
    [
        ("dashboard_start_focus", "25:00"),
        ("qa_subjects", "No subjects added yet"),
        ("qa_schedule", "No study blocks scheduled for this date"),
        ("qa_progress", "Overview Metrics"),
        ("qa_settings", "Study Availability"),
    ],
)
def test_dashboard_action_buttons_navigate(
    button_key: str, expected_text: str
) -> None:
    """Verify Start Focus and quick action buttons on Dashboard navigate to target pages."""
    app_test = AppTest.from_file(str(PROJECT_ROOT / "app.py"))
    app_test.run()
    assert not app_test.exception

    app_test.button(key=button_key).click()
    app_test.run()

    assert not app_test.exception
    markdown_text = "\n".join(element.value for element in app_test.markdown)
    assert expected_text in markdown_text


def test_focus_zone_mode_preview_and_disabled_controls() -> None:
    """Verify Focus Zone defaults to 25:00, switches modes when idle, and disables Start without subjects."""
    app_test = AppTest.from_file(str(PROJECT_ROOT / "pages" / "focus_zone.py"))
    app_test.run()
    assert not app_test.exception

    markdown_text = "\n".join(element.value for element in app_test.markdown)
    assert "25:00" in markdown_text
    assert app_test.button(key="timer_start_btn").disabled is True

    app_test.segmented_control(key="focus_mode_control").set_value("Short Break")
    app_test.run()
    assert not app_test.exception
    assert "05:00" in "\n".join(element.value for element in app_test.markdown)
