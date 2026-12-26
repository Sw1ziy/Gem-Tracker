from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from html import escape
from pathlib import Path

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QMenu, QMessageBox, QPushButton, QSplitter, QTabWidget,
    QTextBrowser, QVBoxLayout, QWidget,
)

from .activity import (
    ACTIVITY_TYPES, CALORIE_KINDS, INTENSITIES, RIDE_TYPES, ActivityRepository,
    cycling_category, cycling_stats, elapsed_seconds, moving_time_seconds, possible_duplicate,
)
from .activity_import import read_activity_import, validate_activity_import, write_cycling_template
from .analytics import within, workout_stats
from .energy import EnergyStore, activity_dates, summarize_energy
from .models import EQUIPMENT, SET_TYPES, WEIGHT_MODES, duration, weekday
from .nutrition import STATUS_LABELS, NutritionStore, read_nutrition, validate_nutrition
from .ui_activity_edit import (
    NUTRITION_FIELDS, ActivityEditor, BatchPreviewDialog, EnergyProfileDialog, NutritionEditor,
    StrengthEstimateDialog, duration_text, picker,
)
from .ui_common import (
    Chart, PeriodFields, button, date_edit, date_value, datestr, error_dialog,
    fill_table, label, number, table,
)


ACTIVITY_LABELS = {
    "strength": "Силовая тренировка", **ACTIVITY_TYPES, "cycling": "Велосипедная поездка",
}
BIKE_TYPES = {"work": "Работа", "leisure": "Прогулки", "other": "Другие поездки"}


def html_table(headings, rows) -> str:
    header = "".join(f"<th>{escape(str(value))}</th>" for value in headings)
    body = "".join(
        "<tr>" + "".join(f'<td style="padding:4px 8px">{escape(str(value))}</td>' for value in row) + "</tr>"
        for row in rows
    )
    return f'<table cellspacing="1" cellpadding="2" width="100%"><tr>{header}</tr>{body}</table>'


def text(value) -> str:
    return escape(str(value if value is not None else "—")).replace("\n", "<br>")


def display_value(value) -> str:
    return number(value, precision=2) if isinstance(value, (int, float)) else str(value or "—")


def workout_html(item: dict) -> str:
    data = workout_stats(item)
    lines = [
        f'<h3>{text(item["name"])}</h3>',
        f'<p>{text(item.get("start_time"))} – {text(item.get("end_time"))} · {number(duration(item))} мин · '
        f'{data["working_sets"]} рабочих / {data["warmup_sets"]} разминочных · '
        f'объём {number(data["volume"], partial=data["incomplete_volume"])} кг × повт.</p>',
    ]
    if item.get("notes"):
        lines.append(f'<p>{text(item["notes"])}</p>')
    for exercise in item.get("exercises", []):
        lines.append(f'<h4>{text(exercise["name"])} · {text(EQUIPMENT.get(exercise.get("equipment")))}</h4>')
        if exercise.get("notes"):
            lines.append(f'<p>{text(exercise["notes"])}</p>')
        entries = []
        for entry in exercise.get("sets", []):
            mode = entry.get("weight_mode")
            details = WEIGHT_MODES.get(mode, "—")
            if mode == "bar_plates":
                bar_weight = entry.get("bar_weight_kg")
                if bar_weight is None:
                    bar_weight = exercise.get("bar_weight_kg")
                details = f'Гриф {display_value(bar_weight)}, блины {display_value(entry.get("plates_weight_kg"))}'
            kind = SET_TYPES.get(entry.get("type"), "—")
            if entry.get("failure") and entry.get("type") != "failure":
                kind += " · отказ"
            entries.append((
                entry.get("number", "—"), display_value(entry.get("weight_kg")), display_value(entry.get("reps")),
                kind, display_value(entry.get("rest_seconds")), details, entry.get("notes") or "—",
            ))
        if entries:
            lines.append(html_table(("№", "кг", "Повт.", "Тип", "Отдых, с", "Запись веса", "Комментарий"), entries))
    return "".join(lines)


def activity_html(item: dict) -> str:
    fields = [
        ("Интервал", f'{item.get("start_time") or "—"} – {item.get("end_time") or "—"}'),
        ("Длительность", duration_text(elapsed_seconds(item))),
        ("Интенсивность", INTENSITIES.get(item.get("intensity"))),
    ]
    if item.get("type") in {"cycling", "courier"}:
        fields.extend([
            ("Тип поездки", RIDE_TYPES.get(item.get("ride_type"))), ("Маршрут", item.get("route")),
            ("Движение", duration_text(moving_time_seconds(item))),
            ("Остановки", duration_text(item.get("stopped_seconds"))),
            ("Дистанция, км", item.get("distance_km")), ("Средняя скорость, км/ч", item.get("average_speed_kmh")),
            ("Максимальная скорость, км/ч", item.get("max_speed_kmh")), ("Набор высоты, м", item.get("elevation_gain_m")),
            ("Сброс высоты, м", item.get("elevation_loss_m")),
        ])
    fields.extend([
        ("Средний пульс, уд/мин", item.get("average_hr_bpm")), ("Максимальный пульс, уд/мин", item.get("max_hr_bpm")),
        ("Вес, кг", item.get("weight_kg")), ("Внешняя оценка, ккал", item.get("calories_kcal")),
        ("Вид оценки", CALORIE_KINDS.get(item.get("calories_kind"))), ("Источник оценки", item.get("calories_source")),
        ("Метод", item.get("calories_method")), ("Допущения", item.get("calories_assumptions")),
        ("Данные", item.get("data_source")), ("Ограничения", item.get("data_quality")), ("Комментарий", item.get("notes")),
    ])
    if item.get("attachment_name"):
        fields.append(("HTML-оригинал", item["attachment_name"]))
    return (
        f'<h3>{text(item["name"])}</h3><p>{text(ACTIVITY_LABELS.get(item["type"]))}</p>'
        + html_table(("Показатель", "Значение"), [(name, display_value(value)) for name, value in fields])
    )


def compare_rows(rows: list[dict], storage: ActivityRepository) -> set[int]:
    conflicts = set()
    for index, row in enumerate(rows):
        if storage.duplicate_ids(row):
            conflicts.add(index)
        for previous in range(index):
            if possible_duplicate(rows[previous], row):
                conflicts.update((previous, index))
    return conflicts


class ActivityPage(QWidget):
    def __init__(self, repo, *, on_change, open_workout, create_workout, open_report):
        super().__init__()
        self.repo = repo
        self.storage = ActivityRepository(repo)
        self.nutrition = NutritionStore(repo)
        self.energy = EnergyStore(repo)
        self.on_change = on_change
        self.open_workout, self.create_workout, self.open_report = open_workout, create_workout, open_report
        self.activities = []
        self.workouts = []
        self.journal_rows = []
        self.day_rows = []
        self.bike_rows = []
        self.bike_estimates = {}
        root = QVBoxLayout(self)
        root.addWidget(label("Активность", "title"))
        self.tabs = QTabWidget()
        self.tabs.addTab(self._daily_tab(), "День")
        self.tabs.addTab(self._journal_tab(), "Журнал")
        self.tabs.addTab(self._bicycle_tab(), "Велосипед")
        self.tabs.addTab(self._nutrition_tab(), "Питание")
        root.addWidget(self.tabs, 1)
        self.tabs.currentChanged.connect(self._refresh_tab)

    def set_day(self, value: str) -> None:
        self.day.setDate(QDate.fromString(value, Qt.DateFormat.ISODate))
        self.tabs.setCurrentIndex(0)
        self._refresh_daily()

    def refresh(self) -> None:
        self.activities = self.storage.list_activities()
        self.workouts = self.repo.list_workouts()
        self._refresh_tab(self.tabs.currentIndex())

    def _refresh_tab(self, index: int) -> None:
        (self._refresh_daily, self._refresh_journal, self._refresh_bike, self._refresh_nutrition)[index]()

    def _current_day(self) -> str:
        return date_value(self.day)

    def _move_day(self, offset: int) -> None:
        self.day.setDate(self.day.date().addDays(offset))

    def _daily_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        nav = QHBoxLayout()
        self.day = date_edit()
        self.day.dateChanged.connect(self._refresh_daily)
        nav.addWidget(button("‹", lambda: self._move_day(-1)))
        nav.addWidget(self.day)
        nav.addWidget(button("›", lambda: self._move_day(1)))
        nav.addWidget(button("Сегодня", lambda: self.day.setDate(QDate.currentDate())))
        self.day_title = label("", "section")
        nav.addWidget(self.day_title)
        nav.addStretch()
        nav.addWidget(button("Отчёт за день…", lambda: self.open_report(activity_date=self._current_day())))
        layout.addLayout(nav)

        split = QSplitter()
        details_panel = QWidget()
        details = QVBoxLayout(details_panel)
        details.setContentsMargins(0, 0, 0, 0)
        self.day_table = table(("Тип", "Запись", "Начало", "Длительность"))
        self.day_table.cellDoubleClicked.connect(lambda *_: self._open_row(self.day_table, self.day_rows))
        details.addWidget(self.day_table, 1)
        toolbar = QHBoxLayout()
        toolbar.addWidget(button("Добавить активность", lambda: self._edit_activity(), primary=True))
        toolbar.addWidget(button("Силовая", lambda: self.create_workout(self._current_day())))
        toolbar.addWidget(button("Открыть", lambda: self._open_row(self.day_table, self.day_rows)))
        toolbar.addStretch()
        details.addLayout(toolbar)
        self.day_detail = QTextBrowser()
        details.addWidget(self.day_detail, 2)
        split.addWidget(details_panel)
        balance_panel = QWidget()
        balance = QVBoxLayout(balance_panel)
        balance.setContentsMargins(0, 0, 0, 0)
        actions = QHBoxLayout()
        actions.addWidget(button("Записать питание", self._edit_selected_day_nutrition))
        actions.addWidget(button("Профиль и цели", self._profile))
        actions.addStretch()
        balance.addLayout(actions)
        self.energy_detail = QTextBrowser()
        balance.addWidget(self.energy_detail, 1)
        split.addWidget(balance_panel)
        split.setSizes([590, 450])
        layout.addWidget(split, 1)
        return widget

    def _journal_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        row = QHBoxLayout()
        self.journal_period = PeriodFields()
        self.journal_kind = picker({"all": "Все активности", **ACTIVITY_LABELS}, "all")
        self.journal_kind.currentIndexChanged.connect(self._refresh_journal)
        row.addWidget(self.journal_period)
        row.addWidget(self.journal_kind)
        row.addWidget(button("Применить", self._refresh_journal))
        layout.addLayout(row)
        self.journal_table = table(("Дата", "Тип", "Запись", "Начало", "Длительность", "Км"))
        self.journal_table.cellDoubleClicked.connect(lambda *_: self._open_row(self.journal_table, self.journal_rows))
        layout.addWidget(self.journal_table, 1)
        actions = QHBoxLayout()
        actions.addWidget(button("Добавить", lambda: self._edit_activity(), primary=True))
        import_button = QPushButton("Импорт…")
        menu = QMenu(import_button)
        menu.addAction("Выбрать файл…", self._import_activity)
        menu.addAction("Сохранить шаблон JSON…", self._save_template)
        import_button.setMenu(menu)
        actions.addWidget(import_button)
        actions.addWidget(button("Открыть", lambda: self._open_row(self.journal_table, self.journal_rows)))
        actions.addWidget(button("Расход силовой…", self._strength_estimate))
        actions.addWidget(button("Сохранить HTML…", self._save_attachment))
        actions.addWidget(button("Удалить", self._delete_activity))
        actions.addStretch()
        layout.addLayout(actions)
        self.journal_period.kind.currentIndexChanged.connect(self._refresh_journal)
        return widget

    def _bicycle_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        row = QHBoxLayout()
        self.bike_period = PeriodFields(selection="month")
        self.bike_category = picker({"all": "Все поездки", **BIKE_TYPES}, "all")
        row.addWidget(self.bike_period)
        row.addWidget(self.bike_category)
        row.addWidget(button("Применить", self._refresh_bike))
        layout.addLayout(row)
        self.bike_chart = Chart()
        graph_options = {
            "distance_km": "Дистанция", "moving_seconds": "Время движения",
            "average_speed_kmh": "Средняя скорость", "elevation_gain_m": "Набор высоты",
            "calories_kcal": "Активные калории",
        }
        self.bike_metric = picker(graph_options, "distance_km")
        layout.addWidget(self.bike_metric, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.bike_chart, 2)
        self.bike_summary = QTextBrowser()
        layout.addWidget(self.bike_summary, 2)
        self.bike_period.kind.currentIndexChanged.connect(self._refresh_bike)
        self.bike_category.currentIndexChanged.connect(self._refresh_bike)
        self.bike_metric.currentIndexChanged.connect(self._bicycle_graph)
        return widget

    def _nutrition_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        row = QHBoxLayout()
        self.nutrition_day = date_edit()
        row.addWidget(label("Дата"))
        row.addWidget(self.nutrition_day)
        row.addWidget(button("Записать итоги…", lambda: self._edit_nutrition(date_value(self.nutrition_day)), primary=True))
        row.addWidget(button("Импорт JSON / CSV…", self._import_nutrition))
        row.addStretch()
        row.addWidget(button("Цели…", self._profile))
        layout.addLayout(row)
        self.nutrition_table = table(("Дата", "Ккал", "Б, г", "Ж, г", "У, г", "Статус", "Комментарий"))
        self.nutrition_table.cellDoubleClicked.connect(lambda *_: self._edit_nutrition_row())
        layout.addWidget(self.nutrition_table)
        actions = QHBoxLayout()
        actions.addWidget(button("Редактировать", self._edit_nutrition_row))
        actions.addWidget(button("Удалить запись", self._delete_nutrition))
        actions.addStretch()
        layout.addLayout(actions)
        self._nutrition_rows = []
        return widget

    def _unified_rows(self) -> list[dict]:
        strengths = [
            {**item, "type": "strength", "duration_seconds": minutes * 60 if (minutes := duration(item)) is not None else None}
            for item in self.workouts
        ]
        return sorted(
            [*self.activities, *strengths],
            key=lambda row: (row["date"], row.get("start_time") or "", row["type"], row["id"]), reverse=True,
        )

    @staticmethod
    def _display_row(item: dict) -> tuple:
        return (ACTIVITY_LABELS[item["type"]], item["name"], item.get("start_time") or "—", duration_text(elapsed_seconds(item)))

    def _refresh_daily(self) -> None:
        selected = self._current_day()
        self.day_title.setText(weekday(selected))
        self.day_rows = [
            item for item in self._unified_rows() if selected in activity_dates(item, strength=item["type"] == "strength")
        ]
        fill_table(self.day_table, (self._display_row(item) for item in self.day_rows))
        self.day_detail.setHtml("".join(workout_html(item) if item["type"] == "strength" else activity_html(item)
                                       for item in self.day_rows) or "<p>На эту дату нет записанных активностей.</p>")
        stop = date.fromisoformat(selected)
        start_month = stop.replace(day=1)
        start_week = stop - timedelta(days=stop.weekday())
        start = min(start_month, start_week)
        interval = [(start + timedelta(days=index)).isoformat() for index in range((stop - start).days + 1)]
        estimates = self.energy.days(interval, self.activities)
        current = estimates[-1]
        week = summarize_energy([item for item in estimates if item["date"] >= start_week.isoformat()])
        month = summarize_energy([item for item in estimates if item["date"] >= start_month.isoformat()])
        self.energy_detail.setHtml(self._energy_html(current, week, month))

    def _refresh_journal(self) -> None:
        try:
            first, last = self.journal_period.bounds()
        except ValueError as exc:
            self.journal_table.setRowCount(0)
            self.journal_rows = []
            self.journal_table.setToolTip(str(exc))
            return
        kind = self.journal_kind.currentData()
        self.journal_rows = [item for item in self._unified_rows()
                             if kind in ("all", item["type"]) and within(item["date"], first, last)]
        fill_table(self.journal_table, (
            (datestr(item["date"]), *self._display_row(item), display_value(item.get("distance_km")))
            for item in self.journal_rows
        ))
        self.journal_table.setToolTip("")

    def _refresh_nutrition(self) -> None:
        self._nutrition_rows = self.nutrition.list_days()
        fill_table(self.nutrition_table, (
            (datestr(item["date"]), *(display_value(item.get(key)) for key, _ in NUTRITION_FIELDS),
             STATUS_LABELS.get(item["status"], item["status"]), item.get("notes") or "—")
            for item in self._nutrition_rows
        ))

    @staticmethod
    def _energy_html(data: dict, week: dict, month: dict) -> str:
        nutrition = data.get("nutrition") or {}
        status = STATUS_LABELS.get(data["status"], "Данных нет")
        fields = [
            ("Потребление, ккал", data["consumed_kcal"]),
            ("Базовый обмен, ккал", data["bmr_kcal"]), ("Обычная активность, ккал", data["routine_kcal"]),
            ("Силовые, ккал", data["strength_kcal"]), ("Велосипед, включая курьера", data["cycling_kcal"]),
            ("Другая активность, ккал", data["other_kcal"]), ("Общий расход, ккал", data["total_kcal"]),
            ("Баланс, ккал", data["balance_kcal"]),
        ]
        rows = [(caption, display_value(value)) for caption, value in fields]
        for caption, low, high in (
            ("Диапазон расхода", "total_min_kcal", "total_max_kcal"),
            ("Диапазон баланса", "balance_min_kcal", "balance_max_kcal"),
        ):
            if data[low] is not None and data[high] is not None:
                rows.append((caption, f"{display_value(data[low])} … {display_value(data[high])}"))
        flags = []
        if data.get("forecast"):
            flags.append("прогноз суток")
        if data.get("incomplete"):
            flags.append("неполная оценка")
        if data["balance_kcal"] is not None and flags:
            flags.append("предварительный баланс")
        lines = [
            f"<h3>Энергобаланс{' · ' + ' · '.join(flags) if flags else ''}</h3>",
            html_table(("Показатель", "Оценка"), rows),
        ]
        by_period = []
        for name, summary in (("Неделя", week), ("Месяц", month)):
            by_period.append(
                (name, display_value(summary["average_balance_kcal"]),
                 f'{summary["final_days"]} / {summary["days"]}', summary["provisional_days"], summary["missing_days"])
            )
        lines += ["<h3>Средний баланс, ккал/день</h3>",
                  html_table(("Период", "Средний", "Полные", "Предв.", "Пропуски"), by_period)]
        if any(summary.get("provisional_average_balance_kcal") is not None for summary in (week, month)):
            lines.append(
                f'<p>Предварительное среднее: неделя {display_value(week.get("provisional_average_balance_kcal"))}, '
                f'месяц {display_value(month.get("provisional_average_balance_kcal"))} ккал/день.</p>'
            )

        lines.append(f"<h3>Питание · {text(status)}</h3>")
        goals = data.get("goals") or {}
        scenario = data.get("activity_targets") or {}
        if nutrition.get("notes"):
            lines.append(f'<p>{text(nutrition["notes"])}</p>')
        lines.append(html_table(("Данные", "Факт", "Цель", "Ориентир*"), [
            (caption, display_value(nutrition.get(key)), display_value(goals.get("target_" + key)),
             display_value(scenario.get("target_" + key)))
            for key, caption in NUTRITION_FIELDS
        ]))
        if scenario:
            lines.append("<p>* Сценарий с выбранной долей активных калорий. Если задана цель углеводов, "
                         "добавка показана в углеводном эквиваленте.</p>")
        if data.get("notes"):
            lines.append("<ul>" + "".join(f"<li>{text(item)}</li>" for item in data["notes"]) + "</ul>")
        if data.get("entries"):
            lines.append("<h3>Источники оценок</h3>")
        for entry in data.get("entries", []):
            lines.append(
                f'<p><b>{text(entry.get("name"))}</b> · {display_value(entry.get("counted_kcal"))} ккал<br>'
                f'{text(entry.get("source"))} · {text(entry.get("method"))}</p>'
            )
            if entry.get("assumptions"):
                lines.append("<ul>" + "".join(f"<li>{text(item)}</li>" for item in entry["assumptions"]) + "</ul>")
        return "".join(lines)

    def _refresh_bike(self) -> None:
        try:
            first, last = self.bike_period.bounds()
        except ValueError as exc:
            self.bike_rows = []
            self.bike_summary.setPlainText(str(exc))
            self._bicycle_graph()
            return
        selected = self.bike_category.currentData()
        category = None if selected == "all" else selected
        self.bike_rows = [
            item for item in self.activities if cycling_category(item) is not None
            and category in (None, cycling_category(item)) and within(item["date"], first, last)
        ]
        dates = {day for item in self.bike_rows for day in activity_dates(item)}
        calculations = self.energy.days(sorted(dates), self.activities)
        totals: dict[int, float] = defaultdict(float)
        for day in calculations:
            for entry in day.get("entries", []):
                if entry["type"] in ("cycling", "courier") and entry.get("counted_kcal") is not None:
                    totals[entry["id"]] += entry["counted_kcal"]
        self.bike_estimates = dict(totals)
        summary = cycling_stats(self.bike_rows, first, last, energy_estimates=self.bike_estimates)
        missing = summary["missing"]
        metrics = (
            ("Поездки", "count", False), ("Дистанция, км", "distance_km", False),
            ("Время движения", "moving_seconds", True), ("Общее время", "duration_seconds", True),
            ("Средняя скорость, км/ч", "average_speed_kmh", False), ("Набор высоты, м", "elevation_gain_m", False),
            ("Оценка активных калорий", "calories_kcal", False), ("Средняя дистанция за день, км", "average_distance_per_day_km", False),
        )
        rows = []
        for title, key, time_value in metrics:
            unknown = missing.get(key, missing.get("distance_km", 0) if key == "average_distance_per_day_km" else 0)
            coverage = f"без данных: {unknown}" if unknown else "—"
            rows.append((title, duration_text(summary[key]) if time_value else display_value(summary[key]), coverage))
        for title, item, time_value in (
            ("Рекорд дистанции", summary["distance_record"], False),
            ("Рекорд длительности", summary["duration_record"], True),
        ):
            value = duration_text(item["value"]) if item and time_value else display_value(item["value"]) + " км" if item else "—"
            rows.append((title, value, f'{datestr(item["date"])} · {item["name"]}' if item else "—"))
        self.bike_summary.setHtml(
            html_table(("Показатель", "Значение", "Примечание"), rows)
            + "<p>Средняя скорость учитывает поездки с известными дистанцией и временем движения. "
            "Оценка активных калорий учитывает пересечения с другими нагрузками.</p>"
        )
        self._bicycle_graph()

    def _bicycle_graph(self) -> None:
        key = self.bike_metric.currentData()
        grouped = defaultdict(list)
        for item in self.bike_rows:
            grouped[item["date"]].append(item)
        days = sorted(grouped)
        values = [cycling_stats(grouped[day], energy_estimates=self.bike_estimates)[key] for day in days]
        if key == "moving_seconds":
            values = [value / 60 if value is not None else None for value in values]
        unit = {
            "distance_km": "км", "moving_seconds": "мин", "average_speed_kmh": "км/ч",
            "elevation_gain_m": "м", "calories_kcal": "ккал",
        }[key]
        title = self.bike_metric.currentText()
        self.bike_chart.draw_series(self.repo.get_setting("theme", "dark"), title,
                                    [(title, days, values)], ordinate=unit)

    @staticmethod
    def _selection(widget, rows):
        index = widget.currentRow()
        return rows[index] if 0 <= index < len(rows) else None

    def _open_row(self, widget, rows) -> None:
        row = self._selection(widget, rows)
        if row and row["type"] == "strength":
            self.open_workout(row["id"])
        elif row:
            self._edit_activity(row)

    def _edit_activity(self, row: dict | None = None, *, attachment: Path | None = None) -> None:
        dialog = ActivityEditor(self.storage, self._current_day(), row, self, attachment=attachment)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.on_change()

    def _edit_nutrition(self, selected: str) -> None:
        dialog = NutritionEditor(self.nutrition, selected, self.nutrition.get_day(selected), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.on_change()

    def _edit_selected_day_nutrition(self) -> None:
        self._edit_nutrition(self._current_day())

    def _edit_nutrition_row(self) -> None:
        row = self._selection(self.nutrition_table, self._nutrition_rows)
        if row:
            self._edit_nutrition(row["date"])

    def _delete_nutrition(self) -> None:
        row = self._selection(self.nutrition_table, self._nutrition_rows)
        if row and self._confirm(self, "Удалить питание?", f'Будут удалены итоги за {datestr(row["date"])}.'):
            error_dialog(self, lambda: self.nutrition.delete_day(row["date"]))
            self.on_change()

    def _delete_activity(self) -> None:
        row = self._selection(self.journal_table, self.journal_rows)
        if not row:
            return
        if row["type"] == "strength":
            QMessageBox.information(self, "Силовая тренировка", "Откройте раздел «Тренировки», чтобы удалить силовую запись.")
        elif self._confirm(self, "Удалить активность?", row["name"]):
            error_dialog(self, lambda: self.storage.delete_activity(row["id"]))
            self.on_change()

    def _strength_estimate(self) -> None:
        row = self._selection(self.journal_table, self.journal_rows)
        if row and row["type"] == "strength":
            self.edit_strength_estimate(row)

    def edit_strength_estimate(self, workout: dict) -> None:
        dialog = StrengthEstimateDialog(self.energy, workout, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.on_change()

    def _profile(self) -> None:
        if EnergyProfileDialog(self.repo, self).exec() == QDialog.DialogCode.Accepted:
            self.on_change()

    def _save_attachment(self) -> None:
        row = self._selection(self.journal_table, self.journal_rows)
        if not row or row["type"] == "strength":
            return
        attachment = self.storage.get_attachment(row["id"])
        if not attachment:
            QMessageBox.information(self, "HTML-оригинал", "У этой активности нет прикреплённого HTML.")
            return
        name, content = attachment
        filename, _ = QFileDialog.getSaveFileName(self, "Сохранить HTML-оригинал", str(Path.home() / name),
                                                  "HTML (*.html *.htm)")
        if filename:
            error_dialog(self, lambda: Path(filename).write_bytes(content))

    @staticmethod
    def _confirm(parent, title: str, message: str) -> bool:
        return QMessageBox.question(
            parent, title, message, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def _save_template(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(
            self, "Сохранить шаблон поездки", str(Path.home() / "cycling_example.json"), "JSON (*.json)",
        )
        if filename:
            error_dialog(self, lambda: write_cycling_template(Path(filename)))

    def _import_activity(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "Импорт активности", "",
            "Поездки и активность (*.json *.csv *.txt *.tsv *.gpx *.html *.htm)")
        if not filename:
            return
        path = Path(filename)
        parsed = read_activity_import(path)
        is_html = path.suffix.casefold() in {".htm", ".html"}
        if is_html and not parsed.document:
            message = "\n".join(parsed.errors) + "\n\nДобавить запись вручную и прикрепить оригинал?"
            if self._confirm(self, "HTML-отчёт", message):
                self._edit_activity(attachment=path)
            return

        def validate(document):
            payload = {"schema_version": 1, "activities": document} if isinstance(document, list) else document
            normalized = validate_activity_import(payload)
            return normalized.document, normalized.activities, normalized.errors, normalized.warnings

        def edit(row, parent):
            dialog = ActivityEditor(self.storage, self._current_day(), row, parent, preview=True)
            return dialog.result_row if dialog.exec() == QDialog.DialogCode.Accepted else None

        def commit(rows, conflicts, parent):
            conflict_choice = None
            if conflicts:
                prompt = QMessageBox(QMessageBox.Icon.Question, "Возможные дубликаты",
                    f'Совпадений: {len(conflicts)}. Выберите, какие поездки сохранить.', parent=parent)
                skip = prompt.addButton("Пропустить совпадения", QMessageBox.ButtonRole.AcceptRole)
                add = prompt.addButton("Сохранить все отдельно", QMessageBox.ButtonRole.ActionRole)
                prompt.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
                prompt.setDefaultButton(skip)
                prompt.exec()
                conflict_choice = prompt.clickedButton()
                if conflict_choice is skip:
                    existing = [row for row in rows if self.storage.duplicate_ids(row)]
                    kept = []
                    for row in rows:
                        if not any(possible_duplicate(row, other) for other in existing + kept):
                            kept.append(row)
                    rows = kept
                elif conflict_choice is not add:
                    return False
            if not rows:
                QMessageBox.information(parent, "Импорт", "После пропуска совпадений новых активностей нет.")
                return False
            if not conflicts and not self._confirm(parent, "Подтвердить импорт", f"Сохранить активностей: {len(rows)}?"):
                return False
            self.storage.import_activities(rows, path.name, attachment=path if is_html else None)
            return True

        dialog = BatchPreviewDialog(
            "Предпросмотр импорта активности", parsed.document, diagnostics=parsed.errors,
            warnings=parsed.warnings, initial_warnings=parsed.warnings, records=parsed.activities,
            validator=validate, edit=edit, conflicts=lambda rows: compare_rows(rows, self.storage),
            render=lambda row: (row.get("date") or "Дата нужна", row.get("name") or "—",
                                f'{display_value(row.get("distance_km"))} км · {ACTIVITY_LABELS.get(str(row.get("type")), "—")}'),
            commit=commit, parent=self, source_json=path if path.suffix.casefold() == ".json" else None,
            can_edit_invalid=(lambda row: not row.get("date")) if path.suffix.casefold() == ".gpx" else None,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.on_change()

    def _import_nutrition(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "Импорт итогов питания", "", "Питание (*.json *.csv)")
        if not filename:
            return
        path = Path(filename)
        parsed = read_nutrition(path)

        def validate(document):
            result = validate_nutrition(document)
            return document, result.records, result.errors, result.warnings

        def edit(row, parent):
            dialog = NutritionEditor(self.nutrition, row["date"], row, parent, preview=True)
            return dialog.result_row if dialog.exec() == QDialog.DialogCode.Accepted else None

        def conflicts(rows):
            dates = set(self.nutrition.conflicting_dates(rows))
            return {index for index, row in enumerate(rows) if row["date"] in dates}

        def commit(rows, matching, parent):
            text_content = f"Сохранить дневных записей: {len(rows)}?"
            if matching:
                dates = ", ".join(datestr(rows[index]["date"]) for index in sorted(matching))
                text_content += f"\nСледующие дни будут обновлены итогами из файла: {dates}."
            if not self._confirm(parent, "Подтвердить импорт питания", text_content):
                return False
            self.nutrition.import_days(rows, replace_existing=bool(matching), source=path.name)
            return True

        dialog = BatchPreviewDialog(
            "Предпросмотр импорта питания", parsed.records, diagnostics=parsed.errors,
            warnings=parsed.warnings, initial_warnings=parsed.warnings, records=parsed.records, validator=validate,
            edit=edit, conflicts=conflicts, commit=commit, parent=self,
            render=lambda row: (
                row.get("date") or "—", STATUS_LABELS.get(str(row.get("status", "draft")), "—"),
                " / ".join(display_value(row.get(key)) for key, _ in NUTRITION_FIELDS),
            ),
            source_json=path if path.suffix.casefold() == ".json" else None,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.on_change()

