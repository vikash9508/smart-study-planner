"""Main Streamlit entry point and multipage navigation for Smart Study Planner."""

import streamlit as st
from components.layout import APP_TITLE, ICON_PATH, PAGE_ROUTES, load_styles
from components.sidebar import (
    render_sidebar_branding,
    render_sidebar_footer,
    render_sidebar_timer_status,
)
from components.timer_state import reconcile_timer_state
from planner.database import get_active_db_path, get_subject, init_db


def build_navigation():
    """Register application pages for st.navigation."""
    pages = [
        st.Page(
            PAGE_ROUTES["dashboard"],
            title="Dashboard",
            icon=":material/dashboard:",
            default=True,
        ),
        st.Page(
            PAGE_ROUTES["subjects"],
            title="Subjects",
            icon=":material/menu_book:",
        ),
        st.Page(
            PAGE_ROUTES["schedule"],
            title="Schedule",
            icon=":material/calendar_month:",
        ),
        st.Page(
            PAGE_ROUTES["focus_zone"],
            title="Focus Zone",
            icon=":material/timer:",
        ),
        st.Page(
            PAGE_ROUTES["progress"],
            title="Progress",
            icon=":material/insights:",
        ),
        st.Page(
            PAGE_ROUTES["settings"],
            title="Settings",
            icon=":material/settings:",
        ),
    ]
    return st.navigation(pages, position="sidebar")


def main() -> None:
    """Initialize SQLite storage, reconcile timer state, and render navigation."""
    page_icon = str(ICON_PATH) if ICON_PATH.is_file() else ":material/school:"
    st.set_page_config(
        page_title=APP_TITLE,
        page_icon=page_icon,
        layout="wide",
        initial_sidebar_state="expanded",
    )
    db_path = get_active_db_path()
    init_db(db_path)
    load_styles()
    render_sidebar_branding()

    timer = reconcile_timer_state(db_path)
    toast_msg = st.session_state.pop("timer_should_toast", None)
    if toast_msg:
        st.toast(toast_msg, icon=":material/check_circle:")

    active_subj_name = None
    if timer.subject_id is not None:
        subj = get_subject(timer.subject_id, db_path=db_path)
        if subj is not None:
            active_subj_name = subj.name

    current_page = build_navigation()
    render_sidebar_timer_status(timer, subject_name=active_subj_name)
    render_sidebar_footer()
    current_page.run()


if __name__ == "__main__":
    main()
