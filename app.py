# -*- coding: utf-8 -*-
"""Тренажёр «ОГЭ, задание 9: синонимичная замена словосочетания» (9 класс).

Этапы: теория → регистрация (ФИ + класс) → режим (тренировка/зачёт) → практика
(заменить словосочетание с одной связью на синонимичное с другой) → результат.
Ответ проверяется без учёта регистра (ё = е, пробелы и дефисы не важны — на бланке
ОГЭ ответ заносится слитно). Результаты пишутся в Google Sheets (вкладка
«результаты_задание9» общей таблицы тренажёров); при сбое — очередь повтора +
локальный CSV. Пароль учителя — раздел статистики.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import re

import pandas as pd
import streamlit as st

import bank
import celebrate
import sheets

st.set_page_config(
    page_title="Тренажёр: ОГЭ задание 9 (9 класс)",
    page_icon="📝",
    layout="centered",
)

# Часовой пояс для журнала: сервер Streamlit Cloud работает в UTC,
# попытки датируем по московскому времени (таймеры попытки — серверные).
MOSCOW_TZ = timezone(timedelta(hours=3))

# ------------------------------------------------------------------ состояние
DEFAULTS = {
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
    "attempt_id": None,         # id попытки: один на попытку (для дедупликации в журнале)
}
for key, value in DEFAULTS.items():
    st.session_state.setdefault(key, value)

# ------------------------------------------------------------------ валидация банка
@st.cache_resource
def _validated_bank():
    """Банк не меняется во время работы приложения — валидация один раз на процесс."""
    return bank.validate_bank()


_bank_problems = _validated_bank()
if _bank_problems:
    st.error("⚠️ Банк заданий повреждён — обратитесь к учителю.\n\n"
             + "\n".join(f"- {p}" for p in _bank_problems[:6]))
    st.stop()


def go(stage: str) -> None:
    st.session_state.stage = stage
    st.rerun()


def clean_name(value: str, max_len: int = 60) -> str:
    """ФИ: только буквы (включая ё), пробелы и дефис; остальное удаляется."""
    cleaned = re.sub(r"[^а-яёa-zA-ZА-ЯЁ\s-]", "", value or "")
    cleaned = " ".join(cleaned.split())
    return cleaned[:max_len]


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


def reset_attempt(mode: str) -> None:
    # неудавшаяся запись прошлой попытки — последний шанс отправки
    flush_msg = None
    if st.session_state.get("pending_row") is not None:
        try:
            ok, msg = sheets.append_result(st.session_state.pending_row)
            flush_msg = ("✅ Результат прошлой попытки: " if ok else
                         "⚠️ Прошлая попытка так и не отправлена: ") + msg
        except Exception as exc:  # noqa: BLE001
            flush_msg = "⚠️ Прошлая попытка так и не отправлена."
    st.session_state.flush_msg = flush_msg
    st.session_state.mode = mode
    st.session_state.quiz = bank.build_quiz(bank.QUIZ_SIZE)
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
    st.session_state.attempt_id = (
        datetime.now(MOSCOW_TZ).strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6]
    )
    now = datetime.now()
    st.session_state.start_ts = now
    if mode == "test":
        st.session_state.deadline = now + timedelta(minutes=bank.QUIZ_TIME_MIN)
    else:
        st.session_state.deadline = None
    st.session_state.stage = "quiz"
    st.rerun()


# ------------------------------------------------------------------ админ
def admin_password() -> str | None:
    try:
        return st.secrets.get("admin_password")
    except Exception:  # noqa: BLE001
        return None


def render_admin() -> None:
    st.title("📊 Статистика (учитель)")
    pwd_ok = st.session_state.get("admin_ok", False)
    if not pwd_ok:
        expected = admin_password()
        if not expected:
            st.info("Пароль администратора не настроен. "
                    "Задайте `admin_password` в разделе Secrets (см. README).")
            return
        if expected == "СМЕНИТЕ_МЕНЯ":
            st.error("Пароль не установлен: в Secrets остался плейсхолдер «СМЕНИТЕ_МЕНЯ».\n\n"
                     "Задайте свой пароль: Settings → Secrets → строка `admin_password`.")
            return
        pwd = st.text_input("Пароль администратора", type="password")
        if st.button("Войти"):
            now = datetime.now()
            lock_until = st.session_state.get("pwd_lock_until")
            if lock_until is not None and now < lock_until:
                secs = int((lock_until - now).total_seconds()) + 1
                st.error(f"Слишком много неверных попыток. Подожди {secs} с и попробуй снова.")
                return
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
        return

    df, source = sheets.load_results()
    if source.startswith("⚠️"):
        st.warning(source)
        return
    st.caption(f"Источник данных: {source}. Попыток: {len(df)}.")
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
    st.download_button("Скачать CSV", csv_bytes, "результаты_тренажёр_задание9.csv", "text/csv")

    if st.button("Выйти из раздела учителя"):
        st.session_state.admin_ok = False
        st.rerun()


# ------------------------------------------------------------------ теория
def render_theory() -> None:
    st.title("📝 Тренажёр: ОГЭ, задание 9")
    st.markdown("**Синонимичная замена словосочетания · 9 класс**")
    with st.expander("📖 Теория (обязательно прочитать)", expanded=True):
        st.markdown(bank.THEORY_MARKDOWN, unsafe_allow_html=False)
    st.write("Дальше: регистрация → тренировка или зачёт. В каждом задании нужно "
             "заменить словосочетание с одной связью на синонимичное с другой и "
             "вписать получившееся словосочетание (на бланке — слитно: «посудаизглины»).")
    if st.button("К заданиям →", type="primary", use_container_width=True):
        go("register")


# ------------------------------------------------------------------ регистрация
def render_register() -> None:
    st.title("👤 Регистрация")
    name = st.text_input("Фамилия и имя", placeholder="Иванов Иван", max_chars=60)
    grade = st.text_input("Класс", placeholder="например, 9а", max_chars=10)
    st.write("**Выбери режим:**")
    mode = st.radio(
        "Режим",
        ["Тренировка (без ограничений)", "Зачёт (одна попытка, таймер)"],
        index=0, label_visibility="collapsed",
    )
    if mode.startswith("Зачёт"):
        st.warning(f"Зачёт: {bank.QUIZ_SIZE} заданий, {bank.QUIZ_TIME_MIN} минут, одна попытка. "
                   "Результат пойдёт учителю с отметкой. "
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
        words = [w for w in name_c.split(" ") if w]
        if len(words) < 2 or any(len(w.strip("-")) < 2 for w in words):
            st.error("Укажи фамилию и имя полностью — минимум два слова "
                     "по две буквы и больше (например, «Иванов Иван»).")
            return
        if grade_c is None:
            st.error('Укажи класс цифрами и буквой, например "9а".')
            return
        st.session_state.student = {"name": name_c, "grade": grade_c}
        reset_attempt(mode_key)


# ------------------------------------------------------------------ таймер
def _timer_line() -> None:
    """Проверка дедлайна на каждом полном перерендере (в зачёте)."""
    if st.session_state.deadline is None or st.session_state.stage != "quiz":
        return
    remaining = st.session_state.deadline - datetime.now()
    if remaining.total_seconds() <= 0:
        st.session_state.time_up = True
        finish_attempt()


@st.fragment(run_every="1s")
def _timer_fragment() -> None:
    """Живой отсчёт под прогресс-баром (обновляется каждую секунду)."""
    if st.session_state.deadline is None or st.session_state.time_up:
        return
    remaining = st.session_state.deadline - datetime.now()
    if remaining.total_seconds() <= 0:
        st.session_state.time_up = True
        try:
            st.rerun(scope="app")   # полный перерендер → _timer_line завершит попытку
        except TypeError:
            pass                    # старая версия API — завершение при следующем клике
        return
    mm, ss = divmod(int(remaining.total_seconds()), 60)
    st.markdown(f"⏱ **Осталось: {mm:02d}:{ss:02d}**")


# ------------------------------------------------------------------ вопросы
def render_question() -> None:
    quiz = st.session_state.quiz
    idx = st.session_state.q_index
    q = quiz[idx]
    total = len(quiz)

    # запрет выделения/копирования текста заданий (скриншоты не блокируются)
    st.markdown("""<style>
[data-testid="stAppViewContainer"] * {
    -webkit-user-select: none !important;
    user-select: none !important;
}
</style>""", unsafe_allow_html=True)

    _timer_line()
    st.progress((idx) / total, text=f"Задание {idx + 1} из {total}")
    _timer_fragment()
    if st.session_state.mode == "test":
        st.caption("Не обновляйте страницу — попытка сбросится.")
    st.caption(f"Ученик: {st.session_state.student['name']} · "
               f"класс {st.session_state.student['grade']}")
    if st.session_state.get("flush_msg"):
        st.caption(st.session_state.flush_msg)

    fb = st.session_state.feedback
    if fb is None:
        _render_ask(q)
    else:
        _render_feedback(fb)


def _render_ask(q: dict) -> None:
    st.markdown(bank.task_text_md(q), unsafe_allow_html=True)
    given = st.text_input(
        "Ответ",
        placeholder="впиши словосочетание слитно",
        max_chars=60,
        autocomplete="off",
    )
    if st.button("Ответить", type="primary", use_container_width=True):
        if not given.strip():
            st.error("Впиши ответ.")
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
    label = "Завершить и показать результат →" \
        if st.session_state.q_index == len(st.session_state.quiz) - 1 else "Следующее задание →"
    if st.button(label, type="primary", use_container_width=True):
        if st.session_state.q_index == len(st.session_state.quiz) - 1:
            finish_attempt()
        else:
            st.session_state.q_index += 1
            st.session_state.feedback = None
            st.rerun()


# ------------------------------------------------------------------ результат
def finish_attempt() -> None:
    answers = st.session_state.answers or []
    total = len(st.session_state.quiz)
    # неотвеченные (в т. ч. из-за таймера) — засчитаны как неверные
    answered = len(answers)
    for q in st.session_state.quiz[answered:]:
        st.session_state.answers.append({
            "phrase": q["phrase"],
            "dir": q["dir"],
            "given": "—",
            "right": " / ".join(q["keys"]),
            "ok": False,
        })

    score = sum(1 for a in st.session_state.answers if a["ok"])
    pct = round(100 * score / total)
    st.session_state.result = {
        "score": score, "total": total, "pct": pct,
        "mark": sheets.mark(pct) if st.session_state.mode == "test" else "—",
    }
    duration = (datetime.now() - st.session_state.start_ts).total_seconds() / 60
    duration = min(duration, bank.QUIZ_TIME_MIN + 1) if st.session_state.mode == "test" else duration

    mistakes = "; ".join(
        f"{a['phrase']} ({bank.THEME_NAMES[a['dir']]}): дано «{a['given']}», "
        f"верно «{a['right']}»"
        for a in st.session_state.answers if not a["ok"]
    ) or "нет ошибок"
    if not st.session_state.get("attempt_id"):
        st.session_state.attempt_id = (
            datetime.now(MOSCOW_TZ).strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6]
        )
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
    # разрез по направлениям (для анализа слабых мест классом)
    for d, code in bank.DIR_CODE.items():
        part = [a for a in st.session_state.answers if a["dir"] == d]
        if part:
            score_t = sum(1 for a in part if a["ok"])
            row[f"тема_{code}"] = f"{score_t}/{len(part)}"
        else:
            row[f"тема_{code}"] = ""

    # защита от двойного завершения (двойной клик / гонка перерендеров):
    # id один на попытку (дубль в таблице уберёт дедупликация по id при чтении),
    # а флаг saved ставится ДО сетевой записи и откатывается при ошибке
    if not st.session_state.saved:
        st.session_state.saved = True
        ok, msg = sheets.append_result(row)
        if ok:
            st.session_state.pending_row = None
            st.session_state.save_msg = "✅ " + msg
        else:
            st.session_state.saved = False
            st.session_state.pending_row = row
            st.session_state.save_msg = "⚠️ " + msg

    st.session_state.stage = "result"
    st.rerun()


def render_result() -> None:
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
            ok, msg = sheets.append_result(st.session_state.pending_row)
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
    c3.metric(title, r["mark"] if st.session_state.mode == "test"
              else "тренировка")
    if st.session_state.mode == "test":
        st.markdown(celebrate.html(r["mark"]), unsafe_allow_html=True)
    else:
        st.markdown(celebrate.html_training(int(r["pct"])), unsafe_allow_html=True)
    st.write("**Шкала отметки:** ≥90% — «5», 70–89% — «4», 50–69% — «3», <50% — «2».")

    # сводка по направлениям
    by_dir = {}
    for a in st.session_state.answers:
        s, m = by_dir.get(a["dir"], (0, 0))
        by_dir[a["dir"]] = (s + (1 if a["ok"] else 0), m + 1)
    weak = [(d, s, m) for d, (s, m) in sorted(by_dir.items()) if s < m]
    if weak:
        st.caption("Слабые места: " + "; ".join(
            f"{bank.THEME_NAMES[d]} ({s}/{m})" for d, s, m in weak))

    wrong = [a for a in st.session_state.answers if not a["ok"]]
    if wrong:
        st.subheader("Разбор ошибок")
        for a in wrong:
            given_part = "" if a["given"] == "—" else f", дано «{md_escape(a['given'])}»"
            st.markdown(
                f"- **{bank.phrase_md(a['phrase'])}** ({bank.THEME_NAMES[a['dir']]}) → верно "
                f"«{bank.answer_md(a['right'])}»{given_part}\n\n"
                f"  {bank.THEME_HINTS[a['dir']]}",
                unsafe_allow_html=True,
            )
    else:
        st.success("Ошибок нет — отличная работа!")

    c1, c2 = st.columns(2)
    if c1.button("🔁 Ещё круг (тренировка)", use_container_width=True):
        reset_attempt("train")
    if c2.button("📖 К теории", use_container_width=True):
        go("theory")


# ------------------------------------------------------------------ роутер
st.sidebar.markdown("### Тренажёр\n**ОГЭ, задание 9** · замена словосочетания · 9 класс")
if st.session_state.stage == "quiz":
    st.sidebar.caption("🔒 Идёт попытка.\nНавигация скрыта до её завершения.")
else:
    if st.sidebar.button("Теория"):
        go("theory")
    if st.sidebar.button("Пройти заново"):
        go("register")
    st.sidebar.divider()
    if st.sidebar.button("🔐 Раздел учителя"):
        go("admin")

stage = st.session_state.stage
attempt_guard(stage == "quiz")
if stage == "theory":
    render_theory()
elif stage == "register":
    render_register()
elif stage == "quiz":
    render_question()
elif stage == "result":
    render_result()
elif stage == "admin":
    render_admin()
