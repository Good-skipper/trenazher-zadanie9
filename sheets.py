# -*- coding: utf-8 -*-
"""Сохранение и чтение результатов: Google Sheets (основное) или локальный CSV (фолбэк).

На Streamlit Cloud используется Google Sheets через сервисный аккаунт (secrets.toml).
Локально (без настроенных secrets) результаты пишутся в results_local.csv рядом с app.py.
Запись дублируется двумя попытками с паузой (транзиентные сбои); при неудаче строка
остаётся в приложении для ручного «Повторить отправку».

Тренажёр «ОГЭ, задание 9: синонимичная замена словосочетания»: результаты пишутся
в общую таблицу тренажёров, вкладка «результаты_задание9»; разрез по темам —
шесть направлений замены словосочетания.
"""

from __future__ import annotations

import os
import time

import pandas as pd
import streamlit as st

RESULT_COLUMNS = [
    "дата_время", "фамилия_имя", "класс", "режим",
    "всего_баллов", "всего_макс", "процент", "отметка",
    "тема_sogl_upr", "тема_upr_sogl", "тема_upr_prim", "тема_prim_upr", "тема_sogl_prim", "тема_prim_sogl",
    "длительность_мин", "ошибки",
    "id_попытки",
]

LOCAL_CSV = os.path.join(os.path.dirname(__file__), "results_local.csv")

NUMERIC_COLUMNS = [
    "всего_баллов", "всего_макс", "процент",
]


def _sheet_url() -> str | None:
    return st.secrets.get("gsheet_url")


def _sheet_name() -> str:
    # общая таблица тренажёров (по умолчанию — таблица тренажёра по причастиям)
    return st.secrets.get("gsheet_name", "Тренажёр_причастия_результаты")


def _worksheet_title() -> str:
    # вкладка этой таблицы; у каждого тренажёра — своя
    return st.secrets.get("gsheet_worksheet", "результаты_задание9")


def _worksheet():
    """Вкладка результатов (создаётся с заголовками, если её нет); защита от гонки."""
    import gspread
    creds = st.secrets["gcp_service_account"]
    gc = gspread.service_account_from_dict(dict(creds))
    url = _sheet_url()
    sh = gc.open_by_url(url) if url else gc.open(_sheet_name())
    title = _worksheet_title()
    try:
        ws = sh.worksheet(title)
    except gspread.WorksheetNotFound:
        try:
            ws = sh.add_worksheet(title=title, rows=1000, cols=len(RESULT_COLUMNS))
            ws.append_row(RESULT_COLUMNS)
        except gspread.APIError:
            # вкладка уже создана параллельным запросом другого ученика
            ws = sh.worksheet(title)
    return ws


def _message(exc: Exception) -> str:
    detail = str(exc)
    if "secrets" in detail or "Secret" in detail:
        return "не настроен доступ к Google Sheets (secrets.toml)"
    return detail[:140]


def _ensure_space(ws) -> None:
    """Расширить грид вкладки, если свободных строк меньше 100.

    Вкладка создаётся на 1000 строк; чтобы append не упал на заполненном
    листе, перед записью проверяется занятость по первому столбцу (дата)
    и при необходимости грид дорастает на 500 строк.
    """
    try:
        used = len(ws.col_values(1) or [])
        if ws.row_count - used < 100:
            ws.add_rows(500)
    except Exception:  # noqa: BLE001
        # не критично: без расширения запись всё равно будет пробоваться
        pass


def append_result(row: dict) -> tuple[bool, str]:
    """Записать попытку. Возвращает (в_google_sheets, сообщение)."""
    values = [row.get(c, "") for c in RESULT_COLUMNS]
    last_exc: Exception | None = None
    for _ in range(2):
        try:
            ws = _worksheet()
            _ensure_space(ws)
            ws.append_row(values, value_input_option="USER_ENTERED")
            return True, "Результат сохранён в Google-таблицу."
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            time.sleep(0.8)
    pd.DataFrame([values], columns=RESULT_COLUMNS).to_csv(
        LOCAL_CSV, mode="a", header=not os.path.exists(LOCAL_CSV),
        index=False, encoding="utf-8-sig",
    )
    return False, (f"Google Sheets недоступен ({_message(last_exc)}). "
                   "Результат временно сохранён локально — нажмите «Повторить отправку».")


def _norm_mark(v) -> str:
    """Отметка → строка «5»/«4»/«3»/«2»/«—» независимо от типа колонки."""
    if v is None or str(v).strip() == "":
        return "—"
    n = pd.to_numeric(v, errors="coerce")
    if pd.notna(n):
        return str(int(n))
    return str(v)


def _tidy(df: pd.DataFrame) -> pd.DataFrame:
    for c in NUMERIC_COLUMNS:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    if "отметка" in df.columns:
        df["отметка"] = df["отметка"].map(_norm_mark)
    # защита от дублей: при потере ответа сервера append_result мог записать
    # попытку дважды (ретрай); по id_попытки остаётся одна строка
    if "id_попытки" in df.columns:
        df = df.drop_duplicates(subset=["id_попытки"], keep="first")
    return df


def load_results() -> tuple[pd.DataFrame, str]:
    """Прочитать все попытки. Возвращает (DataFrame, источник)."""
    try:
        ws = _worksheet()
        rows = ws.get_all_values()
        try:
            if ws.row_count - len(rows) < 100:
                ws.add_rows(500)
        except Exception:  # noqa: BLE001
            pass
        if len(rows) <= 1:
            return pd.DataFrame(columns=RESULT_COLUMNS), "Google-таблица (пуста)"
        header = [h.strip() for h in rows[0]]
        if header[:len(RESULT_COLUMNS)] != RESULT_COLUMNS:
            return pd.DataFrame(columns=RESULT_COLUMNS), (
                "⚠️ Заголовки вкладки «" + _worksheet_title() + "» изменились — проверьте таблицу. "
                f"Ожидалось: {', '.join(RESULT_COLUMNS[:4])}, …")
        df = _tidy(pd.DataFrame(rows[1:], columns=header))
        return df, "Google-таблица"
    except Exception as exc:  # noqa: BLE001
        if os.path.exists(LOCAL_CSV):
            try:
                df = _tidy(pd.read_csv(LOCAL_CSV, encoding="utf-8-sig"))
                return df, f"локальный файл results_local.csv (Google Sheets: {_message(exc)})"
            except Exception as exc2:  # noqa: BLE001
                return pd.DataFrame(columns=RESULT_COLUMNS), f"нет данных ({_message(exc2)})"
        return pd.DataFrame(columns=RESULT_COLUMNS), "нет данных"


def mark(percentage) -> str:
    """Перевод процентов в отметку: >=90 → 5, >=70 → 4, >=50 → 3, иначе 2.

    Нечисловое значение (None, '', произвольная строка) → «—».
    """
    try:
        n = float(percentage)
    except (TypeError, ValueError):
        return "—"
    if pd.isna(n):
        return "—"
    if n >= 90:
        return "5"
    if n >= 70:
        return "4"
    if n >= 50:
        return "3"
    return "2"
