"""Smoke tests for Smart Study Planner imports, theme assets, and app startup."""

from pathlib import Path
import importlib
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure smoke tests never read or modify the user's real data/planner.db."""
    monkeypatch.setenv("SSP_DB_PATH", str(tmp_path / "smoke_planner.db"))


def test_core_packages_import() -> None:
    """Verify required stack packages, planner modules, and UI components import cleanly."""
    for module_name in (
        "streamlit",
        "pandas",
        "plotly",
        "icalendar",
        "sqlite3",
        "planner",
        "planner.models",
        "planner.database",
        "planner.scheduler",
        "planner.pomodoro",
        "planner.progress",
        "planner.replanner",
        "planner.exporter",
        "components",
        "components.timer_state",
        "components.layout",
        "components.sidebar",
        "components.cards",
        "components.charts",
        "components.empty_state",
        "app",
    ):
        module = importlib.import_module(module_name)
        assert module is not None


def test_streamlit_navigation_and_fragment_supported() -> None:
    """Ensure the installed Streamlit version exposes st.fragment, st.navigation, and st.Page."""
    for attr in ("fragment", "navigation", "Page", "switch_page"):
        assert hasattr(st, attr)
        assert callable(getattr(st, attr))


def test_design_assets_exist() -> None:
    """Verify centralized stylesheet, SVG brand assets, and Streamlit config exist."""
    assert (PROJECT_ROOT / "assets" / "styles.css").is_file()
    assert (PROJECT_ROOT / "assets" / "logo.svg").is_file()
    assert (PROJECT_ROOT / "assets" / "icon.svg").is_file()
    assert (PROJECT_ROOT / ".streamlit" / "config.toml").is_file()


def test_app_boots_to_dashboard_without_errors() -> None:
    """Run app.py via Streamlit AppTest and verify Dashboard renders with zero exceptions."""
    app_test = AppTest.from_file(str(PROJECT_ROOT / "app.py"))
    app_test.run()

    assert not app_test.exception
    markdown_text = "\n".join(element.value for element in app_test.markdown)
    assert "Smart Study Planner" in markdown_text
    assert "Plan smarter. Study better. Achieve more." in markdown_text
    assert "Total Subjects" in markdown_text
    assert "0.0 hrs" in markdown_text
