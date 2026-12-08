"""Subjects and syllabus topic management page backed by SQLite."""

from __future__ import annotations

from datetime import date, timedelta
import streamlit as st
from components.cards import render_metric_card, render_subject_summary_card
from components.empty_state import render_empty_state
from components.layout import render_page_header, render_section_header
from planner.database import (
    count_subjects,
    create_subject,
    create_topic,
    create_topics_bulk,
    delete_subject,
    delete_topic,
    get_active_db_path,
    get_subject,
    get_syllabus_completion,
    init_db,
    list_subjects,
    list_topics,
    rename_topic,
    set_topic_completed,
    update_subject,
)
from planner.models import SUBJECT_COLOR_PALETTE, PlannerError, Subject

DIFFICULTY_LABELS: dict[int, str] = {
    1: "1 - Very Easy",
    2: "2 - Easy",
    3: "3 - Moderate",
    4: "4 - Hard",
    5: "5 - Very Hard",
}

STATUS_OPTIONS: dict[str, str] = {
    "all": "All Exams",
    "upcoming": "Upcoming Exams",
    "passed": "Exam Passed",
}

SORT_OPTIONS: dict[str, str] = {
    "exam_date": "Examination Date",
    "name": "Subject Name (A-Z)",
    "difficulty": "Difficulty (High-Low)",
}


def _close_panel() -> None:
    st.session_state["subjects_panel"] = None
    st.session_state["subjects_target_id"] = None
    st.session_state["renaming_topic_id"] = None


def _render_flash_feedback() -> None:
    msg = st.session_state.pop("subjects_flash_success", None)
    if msg:
        st.success(msg)


def _render_add_subject_panel(db_path) -> None:
    with st.container(border=True):
        render_section_header(
            "Add New Subject",
            "Define examination date, difficulty weight (1-5), color tag, and optional starter topics.",
        )
        with st.form("add_subject_form", clear_on_submit=False):
            col1, col2 = st.columns([1.4, 1.0], gap="medium")
            with col1:
                name = st.text_input(
                    "Subject Name",
                    placeholder="e.g., Linear Algebra",
                    key="add_subject_name",
                )
                difficulty = st.selectbox(
                    "Difficulty",
                    options=[1, 2, 3, 4, 5],
                    index=2,
                    format_func=lambda d: DIFFICULTY_LABELS[d],
                    key="add_subject_difficulty",
                )
            with col2:
                exam_date = st.date_input(
                    "Examination Date",
                    value=date.today() + timedelta(days=14),
                    key="add_subject_exam_date",
                )
                color_keys = list(SUBJECT_COLOR_PALETTE.keys())
                color = st.selectbox(
                    "Subject Color",
                    options=color_keys,
                    index=0,
                    format_func=lambda c: f"{SUBJECT_COLOR_PALETTE[c]} ({c})",
                    key="add_subject_color",
                )

            topics_raw = st.text_area(
                "Initial Topics (optional, one per line)",
                placeholder="Vector Spaces\nEigenvalues and Eigenvectors\nOrthogonality",
                height=100,
                key="add_subject_topics",
            )

            btn_save, btn_cancel = st.columns([1, 1], gap="small")
            with btn_save:
                submitted = st.form_submit_button(
                    "Create Subject",
                    type="primary",
                    icon=":material/check:",
                    width="stretch",
                )
            with btn_cancel:
                cancelled = st.form_submit_button(
                    "Cancel",
                    icon=":material/close:",
                    width="stretch",
                )

        if cancelled:
            _close_panel()
            st.rerun()

        if submitted:
            topic_lines = topics_raw.splitlines() if topics_raw else None
            try:
                created = create_subject(
                    name=name,
                    exam_date=exam_date,
                    difficulty=difficulty,
                    color=color,
                    initial_topics=topic_lines,
                    db_path=db_path,
                )
            except PlannerError as exc:
                st.error(str(exc))
            else:
                _close_panel()
                st.session_state["subjects_flash_success"] = (
                    f"Subject '{created.name}' added successfully."
                )
                st.rerun()


def _render_edit_subject_panel(subject: Subject, db_path) -> None:
    with st.container(border=True):
        render_section_header(
            f"Edit Subject: {subject.name}",
            "Update subject details. Existing subjects with past exams remain editable.",
        )
        color_keys = list(SUBJECT_COLOR_PALETTE.keys())
        default_color_idx = (
            color_keys.index(subject.color) if subject.color in color_keys else 0
        )

        with st.form(f"edit_subject_form_{subject.id}"):
            col1, col2 = st.columns([1.4, 1.0], gap="medium")
            with col1:
                name = st.text_input(
                    "Subject Name",
                    value=subject.name,
                    key=f"edit_name_{subject.id}",
                )
                difficulty = st.selectbox(
                    "Difficulty",
                    options=[1, 2, 3, 4, 5],
                    index=subject.difficulty - 1,
                    format_func=lambda d: DIFFICULTY_LABELS[d],
                    key=f"edit_diff_{subject.id}",
                )
            with col2:
                exam_date = st.date_input(
                    "Examination Date",
                    value=date.fromisoformat(subject.exam_date),
                    key=f"edit_date_{subject.id}",
                )
                color = st.selectbox(
                    "Subject Color",
                    options=color_keys,
                    index=default_color_idx,
                    format_func=lambda c: f"{SUBJECT_COLOR_PALETTE[c]} ({c})",
                    key=f"edit_color_{subject.id}",
                )

            btn_save, btn_cancel = st.columns([1, 1], gap="small")
            with btn_save:
                submitted = st.form_submit_button(
                    "Save Changes",
                    type="primary",
                    icon=":material/save:",
                    width="stretch",
                )
            with btn_cancel:
                cancelled = st.form_submit_button(
                    "Cancel",
                    icon=":material/close:",
                    width="stretch",
                )

        if cancelled:
            _close_panel()
            st.rerun()

        if submitted:
            try:
                updated = update_subject(
                    subject_id=subject.id,
                    name=name,
                    exam_date=exam_date,
                    difficulty=difficulty,
                    color=color,
                    db_path=db_path,
                )
            except PlannerError as exc:
                st.error(str(exc))
            else:
                _close_panel()
                st.session_state["subjects_flash_success"] = (
                    f"Subject '{updated.name}' updated."
                )
                st.rerun()


def _render_delete_subject_panel(subject: Subject, db_path) -> None:
    with st.container(border=True):
        render_section_header(
            f"Delete Subject: {subject.name}",
            "Confirm permanent removal of this subject.",
        )
        st.warning(
            f"Deleting '{subject.name}' will permanently remove this subject along with "
            "all its associated topics, planned schedules, and recorded study sessions."
        )
        c1, c2 = st.columns(2, gap="small")
        with c1:
            if st.button(
                "Confirm Delete",
                type="primary",
                icon=":material/delete_forever:",
                width="stretch",
                key=f"confirm_delete_{subject.id}",
            ):
                try:
                    delete_subject(subject.id, db_path=db_path)
                except PlannerError as exc:
                    st.error(str(exc))
                else:
                    _close_panel()
                    st.session_state["subjects_flash_success"] = (
                        f"Subject '{subject.name}' and its related records were deleted."
                    )
                    st.rerun()
        with c2:
            if st.button(
                "Cancel",
                icon=":material/close:",
                width="stretch",
                key=f"cancel_delete_{subject.id}",
            ):
                _close_panel()
                st.rerun()


def _render_topics_panel(subject: Subject, db_path) -> None:
    with st.container(border=True):
        header_col, close_col = st.columns([4, 1], vertical_alignment="center")
        with header_col:
            render_section_header(
                f"Manage Topics · {subject.name}",
                "Add syllabus topics, track completion, rename, or remove items.",
            )
        with close_col:
            if st.button(
                "Close",
                icon=":material/close:",
                width="stretch",
                key=f"close_topics_{subject.id}",
            ):
                _close_panel()
                st.rerun()

        completed, total, pct = get_syllabus_completion(subject.id, db_path=db_path)
        if total > 0 and pct is not None:
            st.progress(
                completed / total,
                text=f"Syllabus Completion: {completed} / {total} topics ({pct:.1f}%)",
            )
        else:
            render_empty_state(
                title="No topics added yet",
                description=(
                    f"Add syllabus topics to '{subject.name}' below to track completion "
                    "progress."
                ),
                icon_key="book",
            )

        st.write("")
        single_tab, bulk_tab = st.tabs(["Add Single Topic", "Add Multiple Topics"])
        with single_tab:
            with st.form(f"add_single_topic_form_{subject.id}", clear_on_submit=True):
                t_col, b_col = st.columns([2.5, 1.1], vertical_alignment="bottom")
                with t_col:
                    new_topic_name = st.text_input(
                        "Topic Name",
                        placeholder="e.g., Matrix Determinants",
                        key=f"single_topic_input_{subject.id}",
                    )
                with b_col:
                    add_one = st.form_submit_button(
                        "Add Topic",
                        type="primary",
                        icon=":material/add:",
                        width="stretch",
                    )
            if add_one:
                try:
                    create_topic(subject.id, new_topic_name, db_path=db_path)
                except PlannerError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["subjects_flash_success"] = "Topic added."
                    st.rerun()

        with bulk_tab:
            with st.form(f"add_bulk_topics_form_{subject.id}", clear_on_submit=True):
                bulk_text = st.text_area(
                    "Topics (one per line)",
                    placeholder="Chapter 1: Foundations\nChapter 2: Core Theorems",
                    height=100,
                    key=f"bulk_topics_input_{subject.id}",
                )
                add_many = st.form_submit_button(
                    "Add Topics",
                    type="primary",
                    icon=":material/playlist_add:",
                )
            if add_many:
                try:
                    created_list = create_topics_bulk(
                        subject.id,
                        bulk_text.splitlines(),
                        db_path=db_path,
                    )
                except PlannerError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["subjects_flash_success"] = (
                        f"Added {len(created_list)} topic(s)."
                    )
                    st.rerun()

        topics = list_topics(subject.id, db_path=db_path)
        if topics:
            st.divider()
            renaming_id = st.session_state.get("renaming_topic_id")
            for topic in topics:
                c_check, c_edit, c_del = st.columns(
                    [2.8, 1.1, 1.1],
                    gap="small",
                    vertical_alignment="center",
                )
                with c_check:
                    checked = st.checkbox(
                        topic.name,
                        value=topic.is_completed,
                        key=f"topic_chk_{topic.id}",
                    )
                    if checked != topic.is_completed:
                        try:
                            set_topic_completed(topic.id, checked, db_path=db_path)
                        except PlannerError as exc:
                            st.error(str(exc))
                        else:
                            st.rerun()

                with c_edit:
                    if st.button(
                        "Rename",
                        icon=":material/edit:",
                        width="stretch",
                        key=f"topic_rename_btn_{topic.id}",
                    ):
                        st.session_state["renaming_topic_id"] = (
                            None if renaming_id == topic.id else topic.id
                        )
                        st.rerun()

                with c_del:
                    if st.button(
                        "Delete",
                        icon=":material/delete:",
                        width="stretch",
                        key=f"topic_del_btn_{topic.id}",
                    ):
                        try:
                            delete_topic(topic.id, db_path=db_path)
                        except PlannerError as exc:
                            st.error(str(exc))
                        else:
                            if renaming_id == topic.id:
                                st.session_state["renaming_topic_id"] = None
                            st.rerun()

                if renaming_id == topic.id:
                    with st.form(f"rename_topic_form_{topic.id}"):
                        r_in, r_save, r_cancel = st.columns([3.0, 1.0, 1.0])
                        with r_in:
                            renamed_val = st.text_input(
                                "New topic name",
                                value=topic.name,
                                label_visibility="collapsed",
                                key=f"rename_topic_val_{topic.id}",
                            )
                        with r_save:
                            save_rename = st.form_submit_button(
                                "Save",
                                type="primary",
                                width="stretch",
                            )
                        with r_cancel:
                            cancel_rename = st.form_submit_button(
                                "Cancel",
                                width="stretch",
                            )
                    if cancel_rename:
                        st.session_state["renaming_topic_id"] = None
                        st.rerun()
                    if save_rename:
                        try:
                            rename_topic(topic.id, renamed_val, db_path=db_path)
                        except PlannerError as exc:
                            st.error(str(exc))
                        else:
                            st.session_state["renaming_topic_id"] = None
                            st.session_state["subjects_flash_success"] = "Topic renamed."
                            st.rerun()


def render() -> None:
    """Render the Subjects management workspace."""
    db_path = get_active_db_path()
    try:
        init_db(db_path)
    except PlannerError as exc:
        st.error(f"Could not initialize local database: {exc}")
        return

    render_page_header(
        title="Subjects",
        subtitle=(
            "Manage your study subjects, exam deadlines, difficulty ratings, "
            "and syllabus topic completion."
        ),
        badge="SQLite Persisted",
        badge_tone="success",
    )

    _render_flash_feedback()

    top_left, top_right = st.columns([3.0, 1.1], gap="medium", vertical_alignment="center")
    with top_left:
        st.caption(
            "All subjects and syllabus topics are saved locally in SQLite (data/planner.db)."
        )
    with top_right:
        if st.button(
            "Add Subject",
            type="primary",
            icon=":material/add:",
            width="stretch",
            key="subjects_add_btn",
        ):
            st.session_state["subjects_panel"] = "add"
            st.session_state["subjects_target_id"] = None
            st.rerun()

    try:
        all_subjects = list_subjects(db_path=db_path)
        total_count = count_subjects(db_path=db_path)
    except PlannerError as exc:
        st.error(str(exc))
        return

    upcoming_count = sum(1 for subj in all_subjects if not subj.is_exam_passed)
    avg_diff = (
        f"{sum(subj.difficulty for subj in all_subjects) / total_count:.1f} / 5"
        if total_count > 0
        else "—"
    )

    k1, k2, k3 = st.columns(3, gap="medium")
    with k1:
        render_metric_card("Total Subjects", str(total_count), "Stored in local database")
    with k2:
        render_metric_card("Upcoming Exams", str(upcoming_count), "Scheduled today or later")
    with k3:
        render_metric_card("Average Difficulty", avg_diff, "Scale 1 (Easy) - 5 (Hard)")

    # Active modal-like inline panel (Add / Edit / Delete / Topics)
    panel = st.session_state.get("subjects_panel")
    target_id = st.session_state.get("subjects_target_id")

    if panel == "add":
        st.write("")
        _render_add_subject_panel(db_path)
    elif panel in {"edit", "delete", "topics"} and target_id is not None:
        target_subject = get_subject(int(target_id), db_path=db_path)
        if target_subject is None:
            _close_panel()
        else:
            st.write("")
            if panel == "edit":
                _render_edit_subject_panel(target_subject, db_path)
            elif panel == "delete":
                _render_delete_subject_panel(target_subject, db_path)
            elif panel == "topics":
                _render_topics_panel(target_subject, db_path)

    st.write("")
    if total_count == 0:
        render_empty_state(
            title="No subjects added yet",
            description=(
                "Click 'Add Subject' above to create your first subject with an "
                "examination date, difficulty rating (1-5), color tag, and optional "
                "syllabus topics."
            ),
            icon_key="book",
            hint="Subjects added here automatically power Dashboard and Focus Zone",
        )
        return

    # Search, Filter & Sort Controls (2 balanced rows for readability across all widths)
    f_search, f_status = st.columns([1.6, 1.0], gap="small")
    with f_search:
        search_query = st.text_input(
            "Search subjects",
            placeholder="Search by subject name...",
            key="subjects_search_query",
        )
    with f_status:
        status_filter = st.selectbox(
            "Exam status",
            options=list(STATUS_OPTIONS.keys()),
            format_func=lambda k: STATUS_OPTIONS[k],
            key="subjects_status_filter",
        )
    f_diff, f_sort = st.columns(2, gap="small")
    with f_diff:
        difficulty_choice = st.selectbox(
            "Difficulty",
            options=["All", 1, 2, 3, 4, 5],
            format_func=lambda v: "All Levels" if v == "All" else DIFFICULTY_LABELS[v],
            key="subjects_difficulty_filter",
        )
    with f_sort:
        sort_by = st.selectbox(
            "Sort by",
            options=list(SORT_OPTIONS.keys()),
            format_func=lambda k: SORT_OPTIONS[k],
            key="subjects_sort_by",
        )

    difficulty_filter = None if difficulty_choice == "All" else int(difficulty_choice)
    filtered_subjects = list_subjects(
        search_query=search_query,
        status_filter=status_filter,
        difficulty_filter=difficulty_filter,
        sort_by=sort_by,
        db_path=db_path,
    )

    if not filtered_subjects:
        st.write("")
        render_empty_state(
            title="No matching subjects",
            description="No subjects match your current search or filter criteria.",
            icon_key="book",
            hint="Try clearing the search box or switching the exam status filter",
        )
        return

    st.write("")
    for idx in range(0, len(filtered_subjects), 2):
        row_cols = st.columns(2, gap="medium")
        for col, subj in zip(row_cols, filtered_subjects[idx : idx + 2]):
            with col:
                with st.container(border=True):
                    render_subject_summary_card(subj)
                    if subj.total_topics > 0 and subj.completion_percentage is not None:
                        st.progress(
                            subj.completed_topics / subj.total_topics,
                            text=(
                                f"{subj.completed_topics} / {subj.total_topics} topics "
                                f"completed ({subj.completion_percentage:.1f}%)"
                            ),
                        )
                    else:
                        st.caption("No topics added yet — click Topics to add a syllabus.")

                    b_topics, b_edit, b_del = st.columns(3, gap="small")
                    with b_topics:
                        if st.button(
                            "Topics",
                            icon=":material/checklist:",
                            width="stretch",
                            key=f"topics_btn_{subj.id}",
                        ):
                            st.session_state["subjects_panel"] = "topics"
                            st.session_state["subjects_target_id"] = subj.id
                            st.session_state["renaming_topic_id"] = None
                            st.rerun()
                    with b_edit:
                        if st.button(
                            "Edit",
                            icon=":material/edit:",
                            width="stretch",
                            key=f"edit_btn_{subj.id}",
                        ):
                            st.session_state["subjects_panel"] = "edit"
                            st.session_state["subjects_target_id"] = subj.id
                            st.rerun()
                    with b_del:
                        if st.button(
                            "Delete",
                            icon=":material/delete:",
                            width="stretch",
                            key=f"delete_btn_{subj.id}",
                        ):
                            st.session_state["subjects_panel"] = "delete"
                            st.session_state["subjects_target_id"] = subj.id
                            st.rerun()


render()
