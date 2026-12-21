# -*- coding: utf-8 -*-
"""Тренажёр «ОГЭ, задание 9: синонимичная замена словосочетания» (9 класс).

Этапы: теория → регистрация (ФИ + класс) → режим (тренировка/зачёт) → практика
(заменить словосочетание с одной связью на синонимичное с другой) → результат.
Ответ проверяется без учёта регистра (ё = е, пробелы и дефисы не важны — на бланке
ОГЭ ответ заносится слитно). Результаты пишутся в Google Sheets (вкладка
«результаты_задание9» общей таблицы тренажёров); при сбое — очередь повтора +
локальный CSV. Пароль учителя — раздел статистики.

Специфика тренажёра (в этом файле и bank.py): банк, нормализация ответа
«все не-буквенные», экран вопроса/разбора, разрез журнала по 6 направлениям.
Общий код всех тренажёров — в core.py (ядро; версия видна в разделе учителя).
"""

from __future__ import annotations

import re

import streamlit as st

import bank
import core

CFG = {
    # интерфейс
    "page_title": "Тренажёр: ОГЭ задание 9 (9 класс)",
    "page_icon": "📝",
    "header": "📝 Тренажёр: ОГЭ, задание 9",
    "subheader": "**Синонимичная замена словосочетания · 9 класс**",
    "intro_md": ("Дальше: регистрация → тренировка или зачёт. В каждом задании нужно "
                 "заменить словосочетание с одной связью на синонимичное с другой и "
                 "вписать получившееся словосочетание (на бланке — слитно: «посудаизглины»)."),
    "sidebar_md": "### Тренажёр\n**ОГЭ, задание 9** · замена словосочетания · 9 класс",
    "grade_example": "9а",
    # попытка
    "quiz_size": bank.QUIZ_SIZE,
    "quiz_time_min": bank.QUIZ_TIME_MIN,
    "answer_placeholder": "впиши словосочетание слитно",
    "answer_max_chars": 60,
    "empty_answer_msg": "Впиши ответ.",
    # журнал
    "worksheet_default": bank.WORKSHEET_DEFAULT,
    "use_worksheet_secret": True,
    "csv_filename": bank.CSV_NAME,
    "columns": bank.JOURNAL_COLUMNS,
    "numeric_columns": bank.JOURNAL_NUMERIC,
    "legacy_header": None,
    # контент и колбэки
    "theory_md": bank.THEORY_MARKDOWN,
    "build_quiz": lambda mode: bank.build_quiz(bank.QUIZ_SIZE),
}

st.set_page_config(page_title=CFG["page_title"], page_icon=CFG["page_icon"],
                   layout="centered")
core.init_state()
core.validate_bank_guard()


# ------------------------------------------------------------------ колбэки журнала
def _unanswered_entry(q: dict) -> dict:
    return {"phrase": q["phrase"], "dir": q["dir"], "given": "—",
            "right": " / ".join(q["keys"]), "ok": False}


def _mistakes_line(a: dict) -> str:
    return (f"{a['phrase']} ({bank.THEME_NAMES[a['dir']]}): дано «{a['given']}», "
            f"верно «{a['right']}»")


def _stat_columns(answers: list[dict]) -> dict:
    # разрез по направлениям (для анализа слабых мест классом)
    out = {}
    for d, code in bank.DIR_CODE.items():
        part = [a for a in answers if a["dir"] == d]
        out[f"тема_{code}"] = (f"{sum(1 for a in part if a['ok'])}/{len(part)}"
                               if part else "")
    return out


def _weak_caption(answers: list[dict]) -> str | None:
    by_dir = {}
    for a in answers:
        s, m = by_dir.get(a["dir"], (0, 0))
        by_dir[a["dir"]] = (s + (1 if a["ok"] else 0), m + 1)
    weak = [(d, s, m) for d, (s, m) in sorted(by_dir.items()) if s < m]
    if not weak:
        return None
    return "Слабые места: " + "; ".join(
        f"{bank.THEME_NAMES[d]} ({s}/{m})" for d, s, m in weak)


def _mistakes_lines(wrong: list[dict]) -> list[str]:
    lines = []
    for a in wrong:
        given_part = "" if a["given"] == "—" else f", дано «{core.md_escape(a['given'])}»"
        lines.append(
            f"- **{bank.phrase_md(a['phrase'])}** ({bank.THEME_NAMES[a['dir']]}) → верно "
            f"«{bank.answer_md(a['right'])}»{given_part}\n\n"
            f"  {bank.THEME_HINTS[a['dir']]}")
    return lines


def finish() -> None:
    core.finish_attempt(CFG, unanswered_entry=_unanswered_entry,
                        mistakes_line=_mistakes_line, stat_columns=_stat_columns)


# ------------------------------------------------------------------ экран вопроса
def _render_ask(q: dict) -> None:
    st.markdown(bank.task_text_md(q), unsafe_allow_html=True)
    given = st.text_input("Ответ", placeholder=CFG["answer_placeholder"],
                          max_chars=CFG["answer_max_chars"], autocomplete="off")
    if st.button("Ответить", type="primary", use_container_width=True):
        if not given.strip():
            st.error(CFG["empty_answer_msg"])
        else:
            _record(q, given)


def _record(q: dict, given: str) -> None:
    ok = bank.check_answer(given, q["keys"])
    st.session_state.flush_msg = None  # статус досылки прошлой попытки уже неактуален
    st.session_state.answers.append({
        "phrase": q["phrase"],
        "dir": q["dir"],
        "given": given.strip(),
        "right": " / ".join(q["keys"]),
        "ok": ok,
    })
    st.session_state.feedback = {
        "ok": ok,
        "phrase": q["phrase"],
        "dir": q["dir"],
        "right": " / ".join(q["keys"]),
        "expl": bank.explain(q),
    }
    st.rerun()


def _render_feedback(fb: dict) -> None:
    if fb["ok"]:
        st.success("✅ Верно!")
    else:
        st.error("❌ Неверно.")
    st.markdown(f"**Исходное:** «{bank.phrase_md(fb['phrase'])}» "
                f"({bank.THEME_NAMES[fb['dir']]})", unsafe_allow_html=True)
    st.markdown(fb["expl"])
    core.next_button(finish)


def render_question() -> None:
    core.quiz_screen(CFG, _render_ask, _render_feedback, finish)


# ------------------------------------------------------------------ роутер
screens = {
    "theory": lambda: core.render_theory(CFG),
    "register": lambda: core.render_register(CFG),
    "quiz": render_question,
    "result": lambda: core.render_result(CFG, _weak_caption, _mistakes_lines),
    "admin": lambda: core.render_admin(CFG),
}
core.router(CFG, screens)
