# -*- coding: utf-8 -*-
"""Единое ядро учебных тренажёров «Учительской» (Streamlit).

Здесь общий код всех тренажёров: журнал Google Sheets/CSV, жизненный цикл
попытки (attempt_id, очередь повтора записи), «защита от дурака», экраны
теория/регистрация/результат/раздел учителя и празднование. Специфика
тренажёра — банк заданий, экран вопроса, нормализация ответа, разрез журнала
по темам/блокам — остаётся в его bank.py и app.py и передаётся в ядро через
словарь cfg и колбэки (см. docstring ниже).

Версия ядра — CORE_VERSION; показывается учителю в разделе статистики.

cfg (конфигурация тренажёра):
    page_title, page_icon        — заголовок вкладки браузера и иконка
    header, subheader            — шапка экрана теории
    intro_md                     — текст «что дальше» на теории
    sidebar_md                   — текст в сайдбаре
    grade_example                — пример класса в плейсхолдере («9а»)
    quiz_size, quiz_time_min     — размер попытки и длительность зачёта (мин)
    worksheet_default            — вкладка журнала по умолчанию
    use_worksheet_secret         — читать ли секрет gsheet_worksheet
    csv_filename                 — имя CSV-файла экспорта в разделе учителя
    columns, numeric_columns     — схема журнала (id_попытки — последняя колонка)
    legacy_header                — старая схема вкладки для автомиграции (или None)
    theory_md                    — теория (markdown из bank.py)
Колбэки в cfg:
    build_quiz(mode)             — собрать попытку для режима «train»/«test»
    weak_caption(answers)        — строка «Слабые места: …» (или None)
    mistakes_lines(answers)      — список markdown-строк разбора ошибок
    stat_columns(answers)        — {колонка журнала: значение} разрез по темам
    unanswered_entry(q)          — запись ответа для неотвеченного задания
    mistakes_line(a)             — строка одной ошибки для ячейки журнала
"""

from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pandas as pd
import streamlit as st

CORE_VERSION = "1.0"

# Часовой пояс журнала: сервер Streamlit Cloud работает в UTC,
# попытки датируем по московскому времени (таймеры попытки — серверные).
MOSCOW_TZ = timezone(timedelta(hours=3))

# Локальный фолбэк-журнал лежит рядом с ядром (то есть с app.py тренажёра).
LOCAL_CSV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results_local.csv")

# Обязательные колонки журнала любого тренажёра (id_попытки — всегда последняя).
COMMON_COLUMNS = [
    "дата_время", "фамилия_имя", "класс", "режим",
    "всего_баллов", "всего_макс", "процент", "отметка",
    "длительность_мин", "ошибки", "id_попытки",
]


# ------------------------------------------------------------------ состояние
_BASE_DEFAULTS = {
    "stage": "theory",          # theory | register | quiz | result | admin
    "mode": None,               # train | test
    "student": None,            # {"name":…, "grade":…}
    "quiz": None,
    "q_index": 0,
    "feedback": None,           # dict разбор последнего ответа
    "answers": None,            # список результатов по вопросам
    "start_ts": None,
    "deadline": None,
    "saved": False,             # попытка успешно записана в журнал
    "pending_row": None,        # неудачная запись — ждёт «Повторить отправку»
    "save_msg": None,
    "time_up": False,
    "flush_msg": None,          # итог досылки неподтверждённой записи прошлой попытки
    "pwd_fails": 0,             # неверные вводы пароля учителя подряд
    "pwd_lock_until": None,     # до какого момента ввод пароля заблокирован
    "admin_ok": False,          # учитель вошёл в раздел статистики
    "result": None,             # {"score", "total", "pct", "mark"}
    "attempt_id": None,         # id попытки: один на попытку (дедупликация в журнале)
}


def init_state() -> None:
    """Инициализировать session_state базовыми значениями (идемпотентно)."""
    for key, value in _BASE_DEFAULTS.items():
        st.session_state.setdefault(key, value)


def go(stage: str) -> None:
    st.session_state.stage = stage
    st.rerun()


# ------------------------------------------------------------------ валидация банка
@st.cache_resource
def _validated_bank() -> list[str]:
    """Банк не меняется во время работы приложения — валидация один раз на процесс."""
    import bank
    return bank.validate_bank()


def validate_bank_guard() -> None:
    """Валидатор банка на старте приложения: при проблемах — сообщение и stop."""
    problems = _validated_bank()
    if problems:
        st.error("⚠️ Банк заданий повреждён — обратитесь к учителю.\n\n"
                 + "\n".join(f"- {p}" for p in problems[:6]))
        st.stop()


# ------------------------------------------------------------------ ввод и защита
def clean_name(value: str, max_len: int = 60) -> str:
    """ФИ: только буквы (включая ё), пробелы и дефис; остальное удаляется."""
    cleaned = re.sub(r"[^а-яёa-zA-ZА-ЯЁ\s-]", "", value or "")
    cleaned = " ".join(cleaned.split())
    return cleaned[:max_len]


def name_is_full(name: str) -> bool:
    """ФИ считается полным: минимум два слова по две буквы и больше."""
    words = [w for w in (name or "").split(" ") if w]
    return len(words) >= 2 and all(len(w.strip("-")) >= 2 for w in words)


NAME_HINT = ("Укажите фамилию и имя полностью — например, «Иванов Иван». "
             "Так учитель найдёт вас в журнале.")


def clean_grade(value: str) -> str | None:
    """Класс: маска «1-2 цифры + опционально одна буква»; нормализация «9А» → «9а»."""
    m = re.match(r"^\s*(\d{1,2})\s*[-–]?\s*([а-яёa-zА-ЯЁ])?\s*$", value or "")
    if not m:
        return None
    digits, letter = m.group(1), m.group(2)
    return digits + (letter.lower() if letter else "")


def md_escape(value: str) -> str:
    """Экранировать служебные символы markdown (текст ученика не должен ломать разбор)."""
    return re.sub(r"([\\`*_{}\[\]()#+!.<>|~-])", r"\\\1", value or "")


def attempt_guard(active: bool) -> None:
    """Диалог браузера при обновлении/закрытии страницы во время попытки.

    Скрипт регистрирует обработчик beforeunload в окне приложения один раз;
    на каждом перерендере выставляется флаг: диалог показывается, только пока
    идёт попытка (F5 в зачёте/тренировке — с подтверждением, на остальных
    экранах — без). Не гарантируется в отдельных мобильных браузерах.
    """
    flag = "true" if active else "false"
    st.html(
        "<script>(function(){var w=(window.parent===window)?window:window.parent;"
        "if(!w)w=window;"
        "if(!w.__buInstalled){w.__buInstalled=true;"
        "w.addEventListener('beforeunload',function(e){"
        "if(w.__attemptActive){e.preventDefault();e.returnValue='';}});}"
        f"w.__attemptActive={flag};}})();</script>",
        unsafe_allow_javascript=True,
    )


def anti_copy_css() -> None:
    """Запрет выделения/копирования текста заданий (скриншоты не блокируются)."""
    st.markdown("""<style>
[data-testid="stAppViewContainer"] * {
    -webkit-user-select: none !important;
    user-select: none !important;
}
</style>""", unsafe_allow_html=True)


# ------------------------------------------------------------------ таймер
def run_timer(finish_fn) -> None:
    """Проверка дедлайна на каждом полном перерендере (в зачёте)."""
    if st.session_state.deadline is None or st.session_state.stage != "quiz":
        return
    remaining = st.session_state.deadline - datetime.now()
    if remaining.total_seconds() <= 0:
        st.session_state.time_up = True
        finish_fn()


@st.fragment(run_every="1s")
def _timer_fragment() -> None:
    """Живой отсчёт под прогресс-баром (обновляется каждую секунду)."""
    if st.session_state.deadline is None or st.session_state.time_up:
        return
    remaining = st.session_state.deadline - datetime.now()
    if remaining.total_seconds() <= 0:
        st.session_state.time_up = True
        try:
            st.rerun(scope="app")   # полный перерендер → run_timer завершит попытку
        except TypeError:
            pass                    # старая версия API — завершение при следующем клике
        return
    mm, ss = divmod(int(remaining.total_seconds()), 60)
    st.markdown(f"⏱ **Осталось: {mm:02d}:{ss:02d}**")


def timer_fragment() -> None:
    """Живой отсчёт (обёртка для вызова из приложения)."""
    _timer_fragment()


# ------------------------------------------------------------------ журнал
def _sheet_url() -> str | None:
    return st.secrets.get("gsheet_url")


def _sheet_name() -> str:
    # общая таблица тренажёров (по умолчанию — таблица тренажёра по причастиям)
    return st.secrets.get("gsheet_name", "Тренажёр_причастия_результаты")


def _worksheet_title(cfg: dict) -> str:
    if cfg.get("use_worksheet_secret", True):
        return st.secrets.get("gsheet_worksheet", cfg["worksheet_default"])
    return cfg["worksheet_default"]


def header_action(header: list[str], columns: list[str],
                  legacy_header: list[str] | None) -> str:
    """Решение по заголовку вкладки журнала: 'ok' | 'migrate' | 'mismatch'.

    'migrate' — вкладка в старой схеме (без последней колонки id_попытки):
    её можно автоматически дописать, старые строки останутся с пустым id.
    Чистая функция — проверяется selftest без доступа к Google.
    """
    if header == columns:
        return "ok"
    if legacy_header and header == legacy_header and len(header) == len(columns) - 1:
        return "migrate"
    return "mismatch"


def _ensure_schema(ws, cfg: dict) -> None:
    """Автомиграция: дописать колонку id_попытки, если вкладка в старой схеме.

    Выполняется один раз (дальше заголовок совпадает и функция выходит сразу);
    идемпотентна, при сетевом сбое молча пропускается — чтение тогда работает
    со старой схемой, а дедупликация не трогает строки с пустым id.
    """
    try:
        header = [h.strip() for h in (ws.row_values(1) or [])]
    except Exception:  # noqa: BLE001 — не критично, проверим при следующей записи
        return
    if header_action(header, cfg["columns"], cfg.get("legacy_header")) != "migrate":
        return
    try:
        if ws.col_count < len(cfg["columns"]):
            ws.add_cols(len(cfg["columns"]) - ws.col_count)
        ws.update_cell(1, len(cfg["columns"]), cfg["columns"][-1])
    except Exception:  # noqa: BLE001
        pass


def _worksheet(cfg: dict):
    """Вкладка результатов (создаётся с заголовками, если её нет); защита от гонки."""
    import gspread
    creds = st.secrets["gcp_service_account"]
    gc = gspread.service_account_from_dict(dict(creds))
    url = _sheet_url()
    sh = gc.open_by_url(url) if url else gc.open(_sheet_name())
    title = _worksheet_title(cfg)
    try:
        ws = sh.worksheet(title)
    except gspread.WorksheetNotFound:
        try:
            ws = sh.add_worksheet(title=title, rows=1000, cols=len(cfg["columns"]))
            ws.append_row(cfg["columns"])
        except gspread.APIError:
            # вкладка уже создана параллельным запросом другого ученика
            ws = sh.worksheet(title)
    _ensure_schema(ws, cfg)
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


def append_result(cfg: dict, row: dict) -> tuple[bool, str]:
    """Записать попытку. Возвращает (в_google_sheets, сообщение)."""
    values = [row.get(c, "") for c in cfg["columns"]]
    last_exc: Exception | None = None
    for _ in range(2):
        try:
            ws = _worksheet(cfg)
            _ensure_space(ws)
            ws.append_row(values, value_input_option="USER_ENTERED")
            return True, "Результат сохранён в Google-таблицу."
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            time.sleep(0.8)
    pd.DataFrame([values], columns=cfg["columns"]).to_csv(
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


def dedupe_by_attempt(df: pd.DataFrame) -> pd.DataFrame:
    """Схлопнуть строки с одинаковым НЕПУСТЫМ id_попытки (keep=first).

    Строки с пустым id (исторические записи до миграции) не трогаются —
    у них id отсутствует, и схлопывать их по нему нельзя.
    Чистая функция — проверяется selftest.
    """
    if "id_попытки" not in df.columns or df.empty:
        return df
    ids = df["id_попытки"].astype(str).str.strip()
    filled = ids.ne("")
    drop = filled & ids.duplicated(keep="first")
    return df.loc[~drop]


def _tidy(cfg: dict, df: pd.DataFrame) -> pd.DataFrame:
    for c in cfg["numeric_columns"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    if "отметка" in df.columns:
        df["отметка"] = df["отметка"].map(_norm_mark)
    return dedupe_by_attempt(df)


def load_results(cfg: dict) -> tuple[pd.DataFrame, str]:
    """Прочитать все попытки. Возвращает (DataFrame, источник)."""
    try:
        ws = _worksheet(cfg)
        rows = ws.get_all_values()
        try:
            if ws.row_count - len(rows) < 100:
                ws.add_rows(500)
        except Exception:  # noqa: BLE001
            pass
        if len(rows) <= 1:
            return pd.DataFrame(columns=cfg["columns"]), "Google-таблица (пуста)"
        header = [h.strip() for h in rows[0]]
        action = header_action(header, cfg["columns"], cfg.get("legacy_header"))
        if action == "mismatch":
            return pd.DataFrame(columns=cfg["columns"]), (
                "⚠️ Заголовки вкладки «" + _worksheet_title(cfg) + "» изменились — "
                "проверьте таблицу. Ожидалось: " + ", ".join(cfg["columns"][:4]) + ", …")
        if action == "migrate":
            # миграция ещё не применилась (сбой записи заголовка) — старые
            # строки читаются без id, колонка дополняется пустыми значениями
            header = header + [cfg["columns"][-1]]
        df = _tidy(cfg, pd.DataFrame(rows[1:], columns=header))
        return df, "Google-таблица"
    except Exception as exc:  # noqa: BLE001
        if os.path.exists(LOCAL_CSV):
            try:
                df = _tidy(cfg, pd.read_csv(LOCAL_CSV, encoding="utf-8-sig"))
                df = df.reindex(columns=cfg["columns"])
                return df, f"локальный файл results_local.csv (Google Sheets: {_message(exc)})"
            except Exception as exc2:  # noqa: BLE001
                return pd.DataFrame(columns=cfg["columns"]), f"нет данных ({_message(exc2)})"
        return pd.DataFrame(columns=cfg["columns"]), "нет данных"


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


# ------------------------------------------------------------------ попытка
def new_attempt_id() -> str:
    """id попытки: московское время + короткий суффикс uuid."""
    return datetime.now(MOSCOW_TZ).strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6]


def flush_pending(cfg: dict) -> str | None:
    """Последний шанс отправки: дослать неудавшуюся запись прошлой попытки."""
    if st.session_state.get("pending_row") is None:
        return None
    try:
        ok, msg = append_result(cfg, st.session_state.pending_row)
        return ("✅ Результат прошлой попытки: " if ok else
                "⚠️ Прошлая попытка так и не отправлена: ") + msg
    except Exception:  # noqa: BLE001
        return "⚠️ Прошлая попытка так и не отправлена."


def reset_attempt(cfg: dict, mode: str) -> None:
    """Начать попытку: досылка прошлой записи, свежая сборка, id, таймер."""
    st.session_state.flush_msg = flush_pending(cfg)
    st.session_state.mode = mode
    st.session_state.quiz = cfg["build_quiz"](mode)
    st.session_state.q_index = 0
    st.session_state.feedback = None
    st.session_state.answers = []
    st.session_state.saved = False
    st.session_state.pending_row = None
    st.session_state.save_msg = None
    st.session_state.result = None
    st.session_state.time_up = False
    # id попытки выдаётся один раз при старте: даже если финиш сработает дважды,
    # в журнале окажется одна строка с этим id (дедупликация при чтении)
    st.session_state.attempt_id = new_attempt_id()
    now = datetime.now()
    st.session_state.start_ts = now
    if mode == "test":
        st.session_state.deadline = now + timedelta(minutes=cfg["quiz_time_min"])
    else:
        st.session_state.deadline = None
    st.session_state.stage = "quiz"
    st.rerun()


def finish_attempt(cfg: dict, *, unanswered_entry, mistakes_line, stat_columns) -> None:
    """Завершить попытку: неотвеченные как неверные, строка журнала, запись.

    Защита от двойного завершения (двойной клик / гонка перерендеров):
    id один на попытку (дубль в таблице уберёт дедупликация по id при чтении),
    а флаг saved ставится ДО сетевой записи и откатывается при ошибке.
    """
    answers = st.session_state.answers or []
    total = len(st.session_state.quiz)
    # неотвеченные (в т. ч. из-за таймера) — засчитаны как неверные
    answered = len(answers)
    for q in st.session_state.quiz[answered:]:
        st.session_state.answers.append(unanswered_entry(q))

    score = sum(1 for a in st.session_state.answers if a["ok"])
    pct = round(100 * score / total)
    st.session_state.result = {
        "score": score, "total": total, "pct": pct,
        "mark": mark(pct) if st.session_state.mode == "test" else "—",
    }
    duration = (datetime.now() - st.session_state.start_ts).total_seconds() / 60
    duration = min(duration, cfg["quiz_time_min"] + 1) if st.session_state.mode == "test" else duration

    mistakes = "; ".join(mistakes_line(a) for a in st.session_state.answers if not a["ok"]) \
        or "нет ошибок"
    if not st.session_state.get("attempt_id"):
        st.session_state.attempt_id = new_attempt_id()

    row = {
        "дата_время": datetime.now(MOSCOW_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "фамилия_имя": st.session_state.student["name"],
        "класс": st.session_state.student["grade"],
        "режим": "Зачёт" if st.session_state.mode == "test" else "Тренировка",
        "всего_баллов": score, "всего_макс": total, "процент": pct,
        "отметка": st.session_state.result["mark"],
        "длительность_мин": round(duration, 1),
        "ошибки": mistakes,
        "id_попытки": st.session_state.attempt_id,
    }
    row.update(stat_columns(st.session_state.answers) or {})

    if not st.session_state.saved:
        st.session_state.saved = True
        ok, msg = append_result(cfg, row)
        if ok:
            st.session_state.pending_row = None
            st.session_state.save_msg = "✅ " + msg
        else:
            st.session_state.saved = False
            st.session_state.pending_row = row
            st.session_state.save_msg = "⚠️ " + msg

    st.session_state.stage = "result"
    st.rerun()


# ------------------------------------------------------------------ празднование
_CELEBRATE_CSS = """
<style>
@keyframes ce-pop {
  from { transform: scale(.3) rotate(-8deg); opacity: 0; }
  60%  { transform: scale(1.12) rotate(2deg); opacity: 1; }
  to   { transform: scale(1) rotate(0); opacity: 1; }
}
@keyframes ce-rise {
  0%   { transform: translateY(0) rotate(-4deg); opacity: 0; }
  12%  { opacity: 1; }
  100% { transform: translateY(-330px) rotate(6deg); opacity: 0; }
}
@keyframes ce-fall {
  0%   { transform: translateY(-30px); opacity: 0; }
  15%  { opacity: 1; }
  100% { transform: translateY(250px); opacity: 0; }
}
@keyframes ce-wobble {
  0%, 100% { transform: translateY(0) rotate(-3deg); }
  50%      { transform: translateY(-6px) rotate(3deg); }
}
.ce-wrap { position: relative; height: 250px; overflow: hidden; margin: 6px 0 10px; }
.ce-center { position: absolute; inset: 0; display: flex; align-items: center;
  justify-content: center; }
.ce-row { gap: 3vw; }
.ce-col { display: flex; flex-direction: column; align-items: center; gap: 2px;
  position: relative; z-index: 2; max-width: 92%; }
.ce-pct { font-size: clamp(60px, 19vw, 108px); }
.ce-cap { font-size: clamp(17px, 4.4vw, 25px); font-weight: 700; line-height: 1.15;
  text-align: center; margin-top: 2px; }
.ce-cap-gold { color: #c9720f; }
.ce-cap-green { color: #2e7526; }
.ce-cap-blue { color: #2a5aa0; }
.ce-cap-grey { color: #5b6672; }
.ce-digit { position: relative; z-index: 2; font-size: clamp(84px, 26vw, 138px); font-weight: 800; line-height: 1;
  font-family: "Segoe UI", "Trebuchet MS", sans-serif;
  animation: ce-pop .9s cubic-bezier(.2, 1.4, .4, 1); }
.ce-gold  { color: #f0932b; text-shadow: 0 4px 0 #c9720f, 0 10px 22px rgba(240, 147, 43, .45); }
.ce-green { color: #3f9c35; text-shadow: 0 4px 0 #2e7526, 0 10px 22px rgba(63, 156, 53, .4); }
.ce-blue  { color: #3a7bd5; text-shadow: 0 4px 0 #2a5aa0, 0 10px 22px rgba(58, 123, 213, .4); }
.ce-grey  { color: #6b7683; text-shadow: 0 4px 0 #4d5763, 0 10px 22px rgba(107, 118, 131, .35); }
.ce-item { position: absolute; z-index: 1; bottom: 2%; line-height: 1;
  animation-timing-function: linear; animation-fill-mode: both; }
.ce-item.ce-up { animation-name: ce-rise; animation-iteration-count: infinite; }
.ce-item.ce-down { top: 0; bottom: auto; animation-name: ce-fall;
  animation-timing-function: ease-in; animation-iteration-count: infinite; }
.ce-face { font-size: clamp(64px, 18vw, 96px); display: inline-block;
  position: relative; animation: ce-wobble 2.4s ease-in-out infinite; }
.ce-tear { position: absolute; font-size: 20px; animation: ce-fall 2.4s linear infinite; }
@media (prefers-reduced-motion: reduce) {
  .ce-digit, .ce-item, .ce-face, .ce-tear, .ce-pct { animation: none !important; }
}
@media (max-width: 400px) {
  .ce-row { flex-direction: column; gap: 0; }
  .ce-wrap { height: 270px; }
  .ce-col { max-width: 96%; }
}
</style>
"""

_CELEBRATE_LEFT = [4, 12, 20, 28, 36, 44, 52, 60, 68, 76, 84, 92,
                   8, 16, 24, 32, 40, 48, 56, 64]


def _balloons(n: int, size: int = 34) -> str:
    parts = []
    for i in range(n):
        left = _CELEBRATE_LEFT[i % len(_CELEBRATE_LEFT)]
        delay = round(0.25 * (i % 5) + 0.1 * (i // 5), 2)
        dur = 3.4 + 0.5 * (i % 4)
        parts.append(
            f'<span class="ce-item ce-up" style="left:{left}%;font-size:{size}px;'
            f'animation-delay:{delay}s;animation-duration:{dur}s">🎈</span>'
        )
    return "".join(parts)


def _rain(n: int = 16) -> str:
    parts = []
    for i in range(n):
        left = _CELEBRATE_LEFT[i % len(_CELEBRATE_LEFT)]
        delay = round(0.22 * (i % 6), 2)
        dur = 1.5 + 0.35 * (i % 5)
        parts.append(
            f'<span class="ce-item ce-down" style="left:{left}%;font-size:22px;'
            f'animation-delay:{delay}s;animation-duration:{dur}s">💧</span>'
        )
    return "".join(parts)


def _celebrate_scene(mark: str) -> str:
    if mark == "5":
        return '<span class="ce-digit ce-gold">5</span>' + _balloons(16)
    if mark == "4":
        return '<span class="ce-digit ce-green">4</span>' + _balloons(7)
    if mark == "3":
        return '<span class="ce-digit ce-blue">3</span>' + _rain()
    if mark == "2":
        tears = "".join(
            f'<span class="ce-tear" style="left:{x}%;top:52%;'
            f'animation-delay:{d}s">💧</span>'
            for x, d in ((14, 0.2), (70, 1.1), (22, 1.6), (62, 0.7))
        )
        return ('<span class="ce-digit ce-grey">2</span>'
                f'<span class="ce-face">😢{tears}</span>')
    return ""


def celebrate_html(mark: str) -> str:
    """HTML-поздравление для отметки (5/4/3/2); иначе — пустая строка."""
    scene = _celebrate_scene(mark)
    if not scene:
        return ""
    return (f'{_CELEBRATE_CSS}<div class="ce-wrap"><div class="ce-center ce-row">'
            f'{scene}</div></div>')


def celebrate_html_training(pct: int) -> str:
    """HTML-празднование для тренировки по проценту (без отметки)."""
    pct = max(0, min(100, int(pct)))
    if pct >= 90:
        color, cap_cls, cap, scene = "ce-gold", "ce-cap-gold", "Отлично!", _balloons(16)
    elif pct >= 70:
        color, cap_cls, cap, scene = "ce-green", "ce-cap-green", "Хорошо!", _balloons(7)
    elif pct >= 50:
        color, cap_cls, cap, scene = "ce-blue", "ce-cap-blue", "Неплохо, продолжай!", _rain()
    else:
        color, cap_cls, cap, scene = ("ce-grey", "ce-cap-grey",
                                      "Попробуй ещё раз — разбор ниже", "")
    center = (f'<div class="ce-col"><span class="ce-digit ce-pct {color}">{pct}%</span>'
              f'<span class="ce-cap {cap_cls}">{cap}</span></div>')
    return (f'{_CELEBRATE_CSS}<div class="ce-wrap"><div class="ce-center">'
            f'{center}{scene}</div></div>')


# ------------------------------------------------------------------ экраны
def render_theory(cfg: dict) -> None:
    st.title(cfg["header"])
    st.markdown(cfg["subheader"])
    with st.expander("📖 Теория (обязательно прочитать)", expanded=True):
        st.markdown(cfg["theory_md"], unsafe_allow_html=False)
    st.write(cfg["intro_md"])
    if st.button("К заданиям →", type="primary", use_container_width=True):
        go("register")


def render_register(cfg: dict) -> None:
    st.title("👤 Регистрация")
    name = st.text_input("Фамилия и имя", placeholder="Иванов Иван", max_chars=60)
    # мягкая подсказка при вводе неполного ФИ — запуск не блокируется
    if name and not name_is_full(clean_name(name)):
        st.caption(NAME_HINT)
    grade = st.text_input("Класс", placeholder=f"например, {cfg.get('grade_example', '9а')}",
                          max_chars=10)
    st.write("**Выбери режим:**")
    mode = st.radio(
        "Режим",
        ["Тренировка (без ограничений)", "Зачёт (одна попытка, таймер)"],
        index=0, label_visibility="collapsed",
    )
    if mode.startswith("Зачёт"):
        st.warning(f"Зачёт: {cfg['quiz_size']} заданий, {cfg['quiz_time_min']} минут, "
                   "одна попытка. Результат пойдёт учителю с отметкой. "
                   "**Не обновляйте страницу (F5) — попытка сбросится.**")
        start_label = "Начать зачёт"
        mode_key = "test"
    else:
        st.info("Тренировка: столько попыток, сколько нужно; каждая пишется в журнал "
                "с пометкой «Тренировка». После каждого ответа — разбор.")
        start_label = "Начать тренировку"
        mode_key = "train"
    if st.button(start_label, type="primary", use_container_width=True):
        name_c = clean_name(name)
        grade_c = clean_grade(grade)
        if not name_c:
            st.error("Заполни фамилию и имя (только буквы, пробелы и дефис).")
            return
        if not name_is_full(name_c):
            st.caption(NAME_HINT)   # мягкое предупреждение — попытку не блокируем
        if grade_c is None:
            st.error(f'Укажи класс цифрами и буквой, например "{cfg.get("grade_example", "9а")}".')
            return
        st.session_state.student = {"name": name_c, "grade": grade_c}
        reset_attempt(cfg, mode_key)


def quiz_screen(cfg: dict, ask_fn, feedback_fn, finish_fn) -> None:
    """Экран попытки: прогресс, таймер, статус записи; вопрос/разбор — из приложения."""
    quiz = st.session_state.quiz
    idx = st.session_state.q_index
    q = quiz[idx]
    total = len(quiz)

    anti_copy_css()
    run_timer(finish_fn)
    st.progress(idx / total, text=f"Задание {idx + 1} из {total}")
    timer_fragment()
    if st.session_state.mode == "test":
        st.caption("Не обновляйте страницу — попытка сбросится.")
    st.caption(f"Ученик: {st.session_state.student['name']} · "
               f"класс {st.session_state.student['grade']}")
    if st.session_state.get("flush_msg"):
        st.caption(st.session_state.flush_msg)

    fb = st.session_state.feedback
    if fb is None:
        ask_fn(q)
    else:
        feedback_fn(fb)


def next_button(finish_fn) -> None:
    """Кнопка «Следующее задание / Завершить» под разбором ответа."""
    last = st.session_state.q_index == len(st.session_state.quiz) - 1
    label = "Завершить и показать результат →" if last else "Следующее задание →"
    if st.button(label, type="primary", use_container_width=True):
        if last:
            finish_fn()
        else:
            st.session_state.q_index += 1
            st.session_state.feedback = None
            st.rerun()


def render_result(cfg: dict, weak_caption_fn, mistakes_lines_fn) -> None:
    r = st.session_state.get("result")
    st.title("🏁 Результат")
    if not r:
        st.error("Результат не найден — начните попытку заново.")
        if st.button("К регистрации", type="primary"):
            go("register")
        return

    if st.session_state.get("pending_row") is not None:
        st.warning("⚠️ Результат **ещё не записан** в Google-таблицу!\n\n"
                   + (st.session_state.save_msg or ""))
        if st.button("↻ Повторить отправку", type="primary"):
            ok, msg = append_result(cfg, st.session_state.pending_row)
            if ok:
                st.session_state.saved = True
                st.session_state.pending_row = None
                st.session_state.save_msg = "✅ " + msg
            else:
                st.session_state.save_msg = "⚠️ " + msg
            st.rerun()
    elif st.session_state.get("save_msg"):
        st.caption(st.session_state.save_msg)

    if st.session_state.time_up:
        st.warning("⏱ Время вышло — неотвеченные задания засчитаны как неверные.")
    c1, c2, c3 = st.columns(3)
    c1.metric("Баллы", f"{r['score']} / {r['total']}")
    c2.metric("Процент", f"{r['pct']}%")
    title = "Отметка" if st.session_state.mode == "test" else "Режим"
    c3.metric(title, r["mark"] if st.session_state.mode == "test" else "тренировка")
    if st.session_state.mode == "test":
        st.markdown(celebrate_html(r["mark"]), unsafe_allow_html=True)
    else:
        st.markdown(celebrate_html_training(int(r["pct"])), unsafe_allow_html=True)
    st.write("**Шкала отметки:** ≥90% — «5», 70–89% — «4», 50–69% — «3», <50% — «2».")

    weak = weak_caption_fn(st.session_state.answers or [])
    if weak:
        st.caption(weak)

    wrong = [a for a in (st.session_state.answers or []) if not a["ok"]]
    if wrong:
        st.subheader("Разбор ошибок")
        for line in mistakes_lines_fn(wrong):
            st.markdown(line, unsafe_allow_html=True)
    else:
        st.success("Ошибок нет — отличная работа!")

    c1, c2 = st.columns(2)
    if c1.button("🔁 Ещё круг (тренировка)", use_container_width=True):
        reset_attempt(cfg, "train")
    if c2.button("📖 К теории", use_container_width=True):
        go("theory")


# ------------------------------------------------------------------ раздел учителя
def _admin_password() -> str | None:
    try:
        return st.secrets.get("admin_password")
    except Exception:  # noqa: BLE001
        return None


def admin_gate() -> bool:
    """Форма пароля учителя с лимитом: 5 неверных вводов → блок 30 секунд."""
    if st.session_state.get("admin_ok", False):
        return True
    expected = _admin_password()
    if not expected:
        st.info("Пароль администратора не настроен. "
                "Задайте `admin_password` в разделе Secrets (см. README).")
        return False
    if expected == "СМЕНИТЕ_МЕНЯ":
        st.error("Пароль не установлен: в Secrets остался плейсхолдер «СМЕНИТЕ_МЕНЯ».\n\n"
                 "Задайте свой пароль: Settings → Secrets → строка `admin_password`.")
        return False
    pwd = st.text_input("Пароль администратора", type="password")
    if st.button("Войти"):
        now = datetime.now()
        lock_until = st.session_state.get("pwd_lock_until")
        if lock_until is not None and now < lock_until:
            secs = int((lock_until - now).total_seconds()) + 1
            st.error(f"Слишком много неверных попыток. Подожди {secs} с и попробуй снова.")
            return False
        if pwd == expected:
            st.session_state.admin_ok = True
            st.session_state.pwd_fails = 0
            st.session_state.pwd_lock_until = None
            st.rerun()
        else:
            fails = st.session_state.pwd_fails + 1
            if fails >= 5:
                st.session_state.pwd_fails = 0
                st.session_state.pwd_lock_until = now + timedelta(seconds=30)
                st.error("Слишком много неверных попыток. Ввод пароля заблокирован на 30 секунд.")
            else:
                st.session_state.pwd_fails = fails
                st.error(f"Неверный пароль (осталось попыток: {5 - fails}).")
    return False


def render_admin(cfg: dict) -> None:
    st.title("📊 Статистика (учитель)")
    if not admin_gate():
        return

    df, source = load_results(cfg)
    if source.startswith("⚠️"):
        st.warning(source)
        return
    st.caption(f"Источник данных: {source}. Попыток: {len(df)}. Ядро v{CORE_VERSION}.")
    if df.empty:
        st.info("Пока нет ни одной попытки.")
        return

    col1, col2 = st.columns(2)
    grades = ["(все классы)"] + sorted(df["класс"].astype(str).unique())
    modes = ["(все режимы)", "Зачёт", "Тренировка"]
    grade = col1.selectbox("Класс", grades)
    mode = col2.selectbox("Режим", modes)

    view = df
    if grade != "(все классы)":
        view = view[view["класс"].astype(str) == grade]
    if mode != "(все режимы)":
        view = view[view["режим"].astype(str) == mode]

    if view.empty:
        st.info("Под фильтр ничего не попало.")
        return

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Попыток", len(view))
    m2.metric("Средний %", f"{view['процент'].mean():.0f}")
    tests = view[view["режим"] == "Зачёт"]
    m3.metric("Зачётов", len(tests))
    test_marks = pd.to_numeric(tests["отметка"], errors="coerce") if not tests.empty else None
    m4.metric("Ср. отметка",
              f"{test_marks.mean():.1f}" if test_marks is not None and test_marks.notna().any()
              else "—")

    marks = tests["отметка"].value_counts().to_dict()
    st.caption("Отметки за зачёт: " + ", ".join(
        f"«{k}» — {marks.get(k, 0)}" for k in ["5", "4", "3", "2"]))

    st.dataframe(
        view.sort_values("дата_время", ascending=False),
        use_container_width=True, hide_index=True,
    )
    csv_bytes = view.to_csv(index=False).encode("utf-8-sig")
    st.download_button("Скачать CSV", csv_bytes, cfg["csv_filename"], "text/csv")

    if st.button("Выйти из раздела учителя"):
        st.session_state.admin_ok = False
        st.rerun()


# ------------------------------------------------------------------ роутер
def router(cfg: dict, screens: dict) -> None:
    """Сайдбар, защита попытки и маршрутизация по st.session_state.stage."""
    st.sidebar.markdown(cfg["sidebar_md"])
    stage = st.session_state.stage
    if stage == "quiz":
        st.sidebar.caption("🔒 Идёт попытка.\nНавигация скрыта до её завершения.")
    else:
        if st.sidebar.button("Теория"):
            go("theory")
        if st.sidebar.button("Пройти заново"):
            go("register")
        st.sidebar.divider()
        if st.sidebar.button("🔐 Раздел учителя"):
            go("admin")

    attempt_guard(stage == "quiz")
    screen = screens.get(stage) or screens["theory"]
    screen()
