from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, timedelta
from html import escape
from pathlib import Path

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QBrush, QColor, QTextCharFormat
from PySide6.QtWidgets import (
    QCalendarWidget, QComboBox, QFileDialog, QFormLayout, QGridLayout, QHBoxLayout,
    QLineEdit, QMessageBox, QSplitter, QTabWidget, QTextBrowser,
    QVBoxLayout, QWidget,
)

from .activity import ACTIVITY_TYPES, ActivityRepository, elapsed_seconds
from .analytics import exercise_history, period_stats, select_workouts, within, workout_stats
from .energy import activity_dates
from .ui_activity_edit import EnergyProfileDialog, duration_text
from .models import EQUIPMENT, LOAD_TYPES, parse_number, weekday
from .ui_common import (
    Chart, PeriodFields, button, card, datestr, error_dialog, fill_table, folder_start,
    label, number, table,
)


WEIGHT_FACTOR = 2.2046226218487757


def weight_factor(repo) -> float:
    return WEIGHT_FACTOR if repo.get_setting("units") == "imperial" else 1.0


def weight_unit(repo) -> str:
    return "фунт" if repo.get_setting("units") == "imperial" else "кг"


def mass(value, repo, *, partial=False) -> str:
    return number(value * weight_factor(repo) if value is not None else None, partial=partial)


def totals_html(data: dict, repo) -> str:
    unit = weight_unit(repo)
    rows = (
        ("Тренировки", number(data["workouts"])),
        ("Тренировок в неделю", number(data["workout_frequency_per_week"])),
        ("Записи упражнений", number(data["exercises"])),
        ("Длительность, мин", number(data["duration_minutes"], partial=data["incomplete_duration"])),
        ("Рабочие / разминочные подходы", f'{data["working_sets"]} / {data["warmup_sets"]}'),
        ("Повторения", number(data["reps"], partial=data["incomplete_reps"])),
        (f"Рабочий объём, {unit} × повт.", mass(data["working_volume"], repo, partial=data["incomplete_working_volume"])),
        (f"Разминочный объём, {unit} × повт.", mass(data["warmup_volume"], repo, partial=data["incomplete_warmup_volume"])),
        (f"Общий объём, {unit} × повт.", mass(data["volume"], repo, partial=data["incomplete_volume"])),
        ("Известный отдых, с", number(data["rest_total"], partial=data["incomplete_rest"])),
        ("Среднее известное время отдыха, с", number(data["rest_avg"], partial=data["incomplete_rest"])),
    )
    lines = [f'<tr><td style="padding-right:20px">{escape(key)}</td><td><b>{escape(value)}</b></td></tr>' for key, value in rows]
    return "<table>" + "".join(lines) + "</table><p>* Данные за период заполнены частично.</p>"


class Dashboard(QWidget):
    def __init__(self, repo, *, create, import_file, open_workout, report):
        super().__init__()
        self.repo = repo
        self.open_workout = open_workout
        self.last_id = None
        layout = QVBoxLayout(self)
        layout.addWidget(label("Главная", "title"))
        actions = QHBoxLayout()
        actions.addWidget(button("Новая тренировка", create, primary=True))
        actions.addWidget(button("Импортировать", import_file))
        self.last_button = button("Открыть последнюю", self.open_last)
        actions.addWidget(self.last_button)
        actions.addWidget(button("Сформировать отчёт", report))
        actions.addStretch()
        layout.addLayout(actions)

        grid = QGridLayout()
        self.metrics = []
        for index, name in enumerate(("Тренировки за неделю", "Тренировки за месяц", "Время за месяц",
                                      "Подходы за месяц", "Объём за месяц", "Вес тела")):
            panel, content = card()
            value = label("—", "headline")
            content.addWidget(label(name, "muted"))
            content.addWidget(value)
            grid.addWidget(panel, index // 3, index % 3)
            self.metrics.append(value)
        layout.addLayout(grid)

        split = QSplitter()
        recent, content = card()
        content.addWidget(label("Последняя тренировка", "section"))
        self.latest = label("")
        self.latest.setWordWrap(True)
        content.addWidget(self.latest)
        content.addWidget(label("Рекорды", "section"))
        self.records = label("")
        self.records.setWordWrap(True)
        content.addWidget(self.records)
        content.addStretch()
        split.addWidget(recent)
        self.chart = Chart()
        split.addWidget(self.chart)
        split.setStretchFactor(1, 2)
        layout.addWidget(split, 1)

    def open_last(self) -> None:
        if self.last_id is not None:
            self.open_workout(self.last_id)

    def refresh(self) -> None:
        workouts = self.repo.list_workouts()
        today = date.today()
        week = today - timedelta(days=today.weekday())
        month = today.replace(day=1)
        this_month = select_workouts(workouts, month.isoformat(), today.isoformat())
        summary = period_stats(this_month)
        body = next((row for row in self.repo.list_measurements() if row["weight_kg"] is not None), None)
        values = (
            number(len(select_workouts(workouts, week.isoformat(), today.isoformat()))),
            number(summary["workouts"]),
            number(summary["duration_minutes"], partial=summary["incomplete_duration"]) + " мин"
            if summary["duration_minutes"] is not None else "—",
            number(summary["working_sets"] + summary["warmup_sets"]),
            mass(summary["volume"], self.repo, partial=summary["incomplete_volume"]) + f" {weight_unit(self.repo)} × повт."
            if summary["volume"] is not None else "—",
            f'{mass(body["weight_kg"], self.repo)} {weight_unit(self.repo)}' if body else "—",
        )
        for widget, value in zip(self.metrics, values):
            widget.setText(value)
        latest = workouts[0] if workouts else None
        self.last_id = latest["id"] if latest else None
        self.last_button.setEnabled(bool(latest))
        if latest:
            data = workout_stats(latest)
            self.latest.setText(f'{latest["name"]}\n{datestr(latest["date"])} · {weekday(latest["date"])}\n'
                                f'{data["exercises"]} упр. · {data["working_sets"] + data["warmup_sets"]} подх.')
        else:
            self.latest.setText("Тренировки ещё не добавлены.")
        records = sorted(period_stats(workouts)["records"], key=lambda row: row["date"], reverse=True)[:4]
        self.records.setText("\n".join(
            f'{row["name"]} · {mass(row["weight_kg"], self.repo)} {weight_unit(self.repo)} × {row["reps"]}'
            for row in records
        ) or "Появятся после записи рабочих подходов с известным весом и повторениями.")
        keys = [(today - timedelta(days=offset)).isoformat() for offset in range(27, -1, -1)]
        counts = Counter(workout["date"] for workout in workouts)
        self.chart.draw_series(self.repo.get_setting("theme", "dark"), "Активность за 28 дней",
                               [("Тренировки", keys, [counts[key] for key in keys])], bars=True)


class CalendarPage(QWidget):
    def __init__(self, repo, *, open_workout, create_workout, copy_workout, delete_workout, open_day=None):
        super().__init__()
        self.repo = repo
        self.workouts = []
        self.activities = []
        self.activity_days = {}
        self.activity_store = ActivityRepository(repo)
        self.open_day = open_day
        self.day_rows = []
        self.marked = []
        layout = QVBoxLayout(self)
        layout.addWidget(label("Календарь", "title"))
        filters = QHBoxLayout()
        self.period = PeriodFields()
        self.exercise = QComboBox()
        self.muscle = QComboBox()
        filters.addWidget(self.period)
        filters.addWidget(self.exercise)
        filters.addWidget(self.muscle)
        layout.addLayout(filters)
        split = QSplitter()
        self.calendar = QCalendarWidget()
        self.calendar.setGridVisible(True)
        split.addWidget(self.calendar)
        side = QWidget()
        content = QVBoxLayout(side)
        self.heading = label("", "section")
        content.addWidget(self.heading)
        self.sessions = table(("Запись", "Тип / мышцы", "Время", "Подходы", "Объём / км"))
        content.addWidget(self.sessions, 2)
        self.details = QTextBrowser()
        content.addWidget(self.details, 2)
        split.addWidget(side)
        split.setSizes([435, 625])
        layout.addWidget(split, 1)
        controls = QHBoxLayout()
        controls.addWidget(button("Новая силовая", lambda: create_workout(self._selected_date())))
        if self.open_day is not None:
            controls.addWidget(button("Открыть день", lambda: self.open_day(self._selected_date()), primary=True))
        for caption, handler in (("Открыть", open_workout), ("Копировать", copy_workout), ("Удалить", delete_workout)):
            controls.addWidget(button(caption, lambda checked=False, fn=handler: self._with_selection(fn, fn == open_workout)))
        controls.addStretch()
        layout.addLayout(controls)
        self.sessions.cellDoubleClicked.connect(lambda *_: self._with_selection(open_workout, True))
        self.sessions.itemSelectionChanged.connect(self._details)
        self.calendar.selectionChanged.connect(self._day)
        for pick in (self.exercise, self.muscle, self.period.kind):
            pick.currentIndexChanged.connect(self._filters_changed)
        self.period.first.dateChanged.connect(self._filters_changed)
        self.period.last.dateChanged.connect(self._filters_changed)

    def _selected_date(self) -> str:
        return self.calendar.selectedDate().toString(Qt.DateFormat.ISODate)

    def _with_selection(self, fn, open_activity: bool = False) -> None:
        index = self.sessions.currentRow()
        if not 0 <= index < len(self.day_rows):
            return
        item = self.day_rows[index]
        if "type" not in item:
            fn(item["id"])
        elif open_activity and self.open_day is not None:
            self.open_day(item["date"])

    def refresh(self) -> None:
        for picker, title, choices in (
            (self.exercise, "Все упражнения", [(item["name"], item["id"]) for item in self.repo.list_exercises()]),
            (self.muscle, "Все группы", [(name, name) for name in self.repo.muscle_groups()]),
        ):
            current = picker.currentData()
            picker.blockSignals(True)
            picker.clear()
            picker.addItem(title, None)
            for name, key in choices:
                picker.addItem(name, key)
            picker.setCurrentIndex(max(0, picker.findData(current)))
            picker.blockSignals(False)
        self._filters_changed()

    def _filters_changed(self) -> None:
        try:
            first, last = self.period.bounds()
        except ValueError:
            first, last = None, None
            self.workouts = []
            self.activities = []
        else:
            self.workouts = select_workouts(
                self.repo.list_workouts(), first, last, self.exercise.currentData(), self.muscle.currentData(),
            )
            self.activities = [] if self.exercise.currentData() or self.muscle.currentData() else self.activity_store.list_activities(last=last)
        self.activity_days = defaultdict(list)
        for item in [*self.workouts, *self.activities]:
            for day in activity_dates(item, strength="type" not in item):
                if within(day, first, last):
                    self.activity_days[day].append(item)
        for value in self.marked:
            self.calendar.setDateTextFormat(value, QTextCharFormat())
        self.marked = [QDate.fromString(value, Qt.DateFormat.ISODate) for value in self.activity_days]
        fmt = QTextCharFormat()
        fmt.setBackground(QBrush(QColor("#73e0b0")))
        fmt.setForeground(QBrush(QColor("#132920")))
        for value in self.marked:
            self.calendar.setDateTextFormat(value, fmt)
        self._day()

    def _day(self) -> None:
        current = self._selected_date()
        self.heading.setText(f"{datestr(current)} · {weekday(current)} · {weight_unit(self.repo)} × повт. / км")
        self.day_rows = sorted(
            self.activity_days.get(current, []),
            key=lambda item: item.get("start_time") or "", reverse=True,
        )
        display = []
        for item in self.day_rows:
            if "type" in item:
                display.append((item["name"], ACTIVITY_TYPES[item["type"]], duration_text(elapsed_seconds(item)),
                                "—", number(item.get("distance_km"))))
            else:
                data = workout_stats(item)
                display.append((item["name"], ", ".join(item.get("muscle_groups") or []) or "Силовая",
                                number(data["duration_minutes"]) + " мин" if data["duration_minutes"] is not None else "—",
                                data["working_sets"] + data["warmup_sets"],
                                mass(data["volume"], self.repo, partial=data["incomplete_volume"])))
        fill_table(self.sessions, display)
        self._details()

    def _details(self) -> None:
        index = self.sessions.currentRow()
        item = self.day_rows[index] if 0 <= index < len(self.day_rows) else None
        if not item:
            self.details.setPlainText("На выбранную дату нет записей по текущим фильтрам.")
            return
        if "type" in item:
            detail = [item["name"], ACTIVITY_TYPES[item["type"]]]
            if item.get("route"):
                detail.append(item["route"])
            if item.get("notes"):
                detail.append(item["notes"])
            self.details.setPlainText("\n".join(detail))
            return
        lines = [item["name"]]
        for exercise in item.get("exercises") or []:
            sets = exercise.get("sets") or []
            data = workout_stats({"exercises": [exercise]})
            lines.append(f'{exercise["name"]} · {len(sets)} подх. · {mass(data["volume"], self.repo)} {weight_unit(self.repo)} × повт.')
        if item.get("notes"):
            lines.extend(("", item["notes"]))
        self.details.setPlainText("\n".join(lines))


class StatisticsPage(QWidget):
    GENERAL_METRICS = (
        ("Тренировки", "workouts", "шт."), ("Время", "duration_minutes", "мин"),
        ("Объём", "volume", "volume"), ("Подходы", "working_sets", "шт."), ("Средний отдых", "rest_avg", "с"),
    )
    EXERCISE_METRICS = (
        ("Максимальный рабочий вес", "max_working_weight", "mass"), ("Повторения", "reps", "повт."),
        ("Объём", "volume", "volume"), ("Рабочие подходы", "working_sets", "шт."),
        ("Приблизительный 1RM", "estimated_1rm", "mass"),
    )

    def __init__(self, repo):
        super().__init__()
        self.repo = repo
        self.workouts = []
        layout = QVBoxLayout(self)
        layout.addWidget(label("Статистика", "title"))
        filter_row = QHBoxLayout()
        self.period = PeriodFields()
        filter_row.addWidget(self.period)
        filter_row.addWidget(button("Применить", self.apply, primary=True))
        layout.addLayout(filter_row)
        tabs = QTabWidget()
        layout.addWidget(tabs, 1)

        general = QWidget()
        general_layout = QVBoxLayout(general)
        self.general_metric = self._metric_picker(self.GENERAL_METRICS)
        general_layout.addWidget(self.general_metric, 0, Qt.AlignmentFlag.AlignLeft)
        self.general_chart = Chart()
        general_layout.addWidget(self.general_chart, 2)
        split = QSplitter()
        self.summary = QTextBrowser()
        self.groups = table(("Основная группа", "Подходы", "Тренировки"))
        split.addWidget(self.summary)
        split.addWidget(self.groups)
        general_layout.addWidget(split, 3)
        tabs.addTab(general, "Общая")

        exercises = QWidget()
        exercise_layout = QVBoxLayout(exercises)
        row = QHBoxLayout()
        self.exercise = QComboBox()
        self.exercise.setMinimumContentsLength(22)
        self.exercise_metric = self._metric_picker(self.EXERCISE_METRICS)
        row.addWidget(self.exercise, 1)
        row.addWidget(self.exercise_metric)
        exercise_layout.addLayout(row)
        self.exercise_chart = Chart()
        exercise_layout.addWidget(self.exercise_chart, 2)
        self.history = table(("Дата", "Тренировка", "Рабочие", "Макс. вес", "Повторения", "Объём", "1RM"))
        exercise_layout.addWidget(self.history, 3)
        tabs.addTab(exercises, "Упражнение")

        records = QWidget()
        records_layout = QVBoxLayout(records)
        hint = label("Максимальный рабочий вес для одинакового упражнения, оборудования и числа повторений.", "muted")
        hint.setWordWrap(True)
        records_layout.addWidget(hint)
        self.records = table(("Упражнение", "Оборудование", "Повторения", "Вес", "Дата"))
        records_layout.addWidget(self.records)
        tabs.addTab(records, "Рекорды")

        self.general_metric.currentIndexChanged.connect(self._general_graph)
        self.exercise.currentIndexChanged.connect(self._exercise_panel)
        self.exercise_metric.currentIndexChanged.connect(self._exercise_panel)
        self.period.kind.currentIndexChanged.connect(self.apply)

    @staticmethod
    def _metric_picker(metrics) -> QComboBox:
        pick = QComboBox()
        for caption, key, unit in metrics:
            pick.addItem(caption, (key, unit))
        return pick

    def _unit(self, unit: str) -> str:
        if unit == "mass":
            return weight_unit(self.repo)
        if unit == "volume":
            return f"{weight_unit(self.repo)} × повт."
        return unit

    def _chart_values(self, values, unit: str) -> list:
        factor = weight_factor(self.repo) if unit in ("mass", "volume") else 1
        return [value * factor if value is not None else None for value in values]

    def _general_graph(self) -> None:
        key, unit = self.general_metric.currentData()
        grouped = defaultdict(list)
        for workout in self.workouts:
            grouped[workout["date"]].append(workout)
        dates = sorted(grouped)
        values = [period_stats(grouped[day])[key] for day in dates]
        self.general_chart.draw_series(
            self.repo.get_setting("theme", "dark"), self.general_metric.currentText(),
            [(self.general_metric.currentText(), dates, self._chart_values(values, unit))],
            ordinate=self._unit(unit), bars=key == "workouts",
        )

    def _exercise_panel(self) -> None:
        identity = self.exercise.currentData()
        history = exercise_history(self.workouts, identity) if identity else []
        key, unit = self.exercise_metric.currentData()
        series = defaultdict(list)
        for item in history:
            series[item["equipment"], item["load_type"]].append(item)
        self.exercise_chart.draw_series(
            self.repo.get_setting("theme", "dark"), self.exercise_metric.currentText(),
            [
                (f'{EQUIPMENT.get(equipment, "Без оборудования")} · {LOAD_TYPES.get(load, "Не указан")}',
                 [item["date"] for item in rows], self._chart_values([item[key] for item in rows], unit))
                for (equipment, load), rows in series.items()
            ],
            ordinate=self._unit(unit),
        )
        fill_table(self.history, (
            (datestr(item["date"]), item["name"], item["working_sets"],
             mass(item["max_working_weight"], self.repo), number(item["reps"], partial=item["incomplete_reps"]),
             mass(item["volume"], self.repo, partial=item["incomplete_volume"]), mass(item["estimated_1rm"], self.repo))
            for item in reversed(history)
        ))
        for index in (3, 5, 6):
            name = {3: "Макс. вес", 5: "Объём", 6: "1RM"}[index]
            unit = self._unit("volume" if index == 5 else "mass")
            self.history.horizontalHeaderItem(index).setText(f"{name}, {unit}")

    def apply(self) -> None:
        error_dialog(self, self.refresh)

    def refresh(self) -> None:
        try:
            first, last = self.period.bounds()
        except ValueError:
            return
        self.workouts = select_workouts(self.repo.list_workouts(), first, last)
        data = period_stats(self.workouts, first, last)
        self.summary.setHtml(totals_html(data, self.repo))
        groups = sorted(set(data["sets_by_group"]) | set(data["workouts_by_group"]))
        fill_table(self.groups, ((item, data["sets_by_group"].get(item, 0), data["workouts_by_group"].get(item, 0))
                                 for item in groups))
        special = data["special_loads"]
        if any(row["sets"] for row in special.values()):
            self.summary.append("Отдельные нагрузки")
            for mode, caption in (("bodyweight", "Собственный вес"), ("added", "Дополнительное отягощение"),
                                  ("assisted", "Противовес")):
                row = special[mode]
                if row["sets"]:
                    text = f'{caption}: {row["sets"]} подх., {number(row["reps"])} повт.'
                    if mode != "bodyweight":
                        text += f' · {mass(row["weighted_reps"], self.repo, partial=bool(row["unknown_load_sets"]))} {weight_unit(self.repo)} × повт.'
                    self.summary.append(text)
        fill_table(self.records, (
            (row["name"], EQUIPMENT.get(row["equipment"], "—"), row["reps"], mass(row["weight_kg"], self.repo),
             datestr(row["date"])) for row in data["records"]
        ))
        self.records.horizontalHeaderItem(3).setText(f"Вес, {weight_unit(self.repo)}")
        current = self.exercise.currentData()
        self.exercise.blockSignals(True)
        self.exercise.clear()
        for item in self.repo.list_exercises():
            self.exercise.addItem(f'{item["name"]} · {EQUIPMENT.get(item.get("equipment"), "—")}', item["id"])
        self.exercise.setCurrentIndex(max(0, self.exercise.findData(current)))
        self.exercise.blockSignals(False)
        self._general_graph()
        self._exercise_panel()


class SettingsPage(QWidget):
    def __init__(self, repo, on_change):
        super().__init__()
        self.repo = repo
        self.on_change = on_change
        layout = QVBoxLayout(self)
        layout.addWidget(label("Настройки", "title"))
        panel, content = card()
        forms = QFormLayout()
        self.fields = {}
        for key, caption in (("name", "Имя"), ("age", "Возраст"), ("height_cm", "Рост, см"),
                             ("weight_kg", "Вес профиля, кг"), ("goal", "Цель"), ("rest_seconds", "Стандартный отдых, с")):
            field = QLineEdit()
            self.fields[key] = field
            forms.addRow(caption, field)
        self.units = QComboBox()
        self.units.addItem("Килограммы и сантиметры", "metric")
        self.units.addItem("Фунты и дюймы", "imperial")
        forms.addRow("Единицы интерфейса", self.units)
        self.theme = QComboBox()
        self.theme.addItem("Тёмная", "dark")
        self.theme.addItem("Светлая", "light")
        forms.addRow("Тема", self.theme)
        for key, caption in (("reports_dir", "Папка отчётов"), ("backups_dir", "Папка резервных копий")):
            field = QLineEdit()
            self.fields[key] = field
            row = QHBoxLayout()
            row.addWidget(field)
            row.addWidget(button("Обзор…", lambda checked=False, target=field: self._pick_folder(target)))
            forms.addRow(caption, row)
        content.addLayout(forms)
        content.addWidget(button("Сохранить настройки", lambda: error_dialog(self, self._save), primary=True),
                          0, Qt.AlignmentFlag.AlignLeft)
        content.addWidget(button("Профиль расхода и цели…", self._energy_profile), 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(panel)

        backup, backup_layout = card()
        backup_layout.addWidget(label("Резервные копии", "section"))
        self.location = label(str(repo.data_dir), "muted")
        self.location.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        backup_layout.addWidget(self.location)
        actions = QHBoxLayout()
        actions.addWidget(button("Создать ZIP", lambda: error_dialog(self, self._backup)))
        actions.addWidget(button("Восстановить из ZIP", lambda: error_dialog(self, self._restore)))
        actions.addStretch()
        backup_layout.addLayout(actions)
        layout.addWidget(backup)
        layout.addStretch()

    def _energy_profile(self) -> None:
        if EnergyProfileDialog(self.repo, self).exec():
            self.on_change()

    def _pick_folder(self, field: QLineEdit) -> None:
        value = QFileDialog.getExistingDirectory(self, "Выбор папки", folder_start(field.text()))
        if value:
            field.setText(value)

    def refresh(self) -> None:
        for key, field in self.fields.items():
            value = self.repo.get_setting(key)
            field.setText("" if value is None else str(value))
        self.units.setCurrentIndex(max(0, self.units.findData(self.repo.get_setting("units", "metric"))))
        self.theme.setCurrentIndex(max(0, self.theme.findData(self.repo.get_setting("theme", "dark"))))

    def _save(self) -> None:
        values = {key: field.text().strip() for key, field in self.fields.items()}
        for key, title, integer in (
            ("age", "Возраст", True), ("height_cm", "Рост", False), ("weight_kg", "Вес", False),
            ("rest_seconds", "Отдых", True),
        ):
            raw = values[key]
            try:
                parsed = float(raw.replace(",", ".")) if raw else None
            except ValueError as exc:
                raise ValueError(f"{title}: введите число.") from exc
            values[key] = parse_number(parsed, title, integer=integer)
        for key in ("reports_dir", "backups_dir"):
            if values[key] and not Path(values[key]).is_dir():
                raise ValueError(f'Папка недоступна: {values[key]}')
        self.repo.set_settings({**values, "units": self.units.currentData(), "theme": self.theme.currentData()})
        self.on_change()
        QMessageBox.information(self, "Настройки", "Настройки сохранены.")

    def _backup(self) -> None:
        from .files import create_backup

        folder = Path(folder_start(self.repo.get_setting("backups_dir"), self.repo.data_dir))
        target, _ = QFileDialog.getSaveFileName(
            self, "Резервная копия", str(folder / f"GymTracker-{date.today().isoformat()}.zip"), "ZIP (*.zip)",
        )
        if target:
            path = Path(target)
            create_backup(self.repo, self.repo.data_dir, path if path.suffix else path.with_suffix(".zip"))
            QMessageBox.information(self, "Резервная копия", "База данных и оригиналы фотографий сохранены.")

    def _restore(self) -> None:
        from .files import restore_backup

        target, _ = QFileDialog.getOpenFileName(
            self, "Выбор резервной копии", folder_start(self.repo.get_setting("backups_dir"), self.repo.data_dir),
            "ZIP (*.zip)",
        )
        if not target:
            return
        if QMessageBox.question(
            self, "Заменить текущие данные?",
            "Резервная копия заменит текущие тренировки, замеры, фотографии и настройки. Продолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        restore_backup(self.repo, self.repo.data_dir, Path(target))
        self.on_change()
        QMessageBox.information(self, "Восстановление", "Данные восстановлены.")
