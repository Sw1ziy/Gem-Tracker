"""Workout history, exercise library and keyboard-friendly workout editing."""

from __future__ import annotations

import copy
import re
import sqlite3
from datetime import date
from typing import Any

from PySide6.QtCore import QDate, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .analytics import effective_weight, select_workouts, weight_mode, workout_stats
from .models import (
    EQUIPMENT,
    LOAD_TYPES,
    SET_TYPES,
    WEIGHT_MODES,
    Exercise,
    SetEntry,
    Workout,
    duration,
    weekday,
)
from .storage import Repository
from .ui_common import button as _button, label, number

ROLE = Qt.ItemDataRole.UserRole
CHECKED = Qt.CheckState.Checked
UNCHECKED = Qt.CheckState.Unchecked


def _toolbar(*widgets: QWidget) -> QHBoxLayout:
    layout = QHBoxLayout()
    for widget in widgets:
        layout.addWidget(widget)
    layout.addStretch()
    return layout


def _combo(choices: dict[str, str], selected: str | None = None) -> QComboBox:
    combo = QComboBox()
    for key, label in choices.items():
        combo.addItem(label, key)
    if selected is not None:
        _choose(combo, selected)
    return combo


def _choose(combo: QComboBox, value: str | int | None) -> None:
    index = combo.findData(value)
    combo.setCurrentIndex(max(0, index))


def _date_field(value: date | str | None = None) -> QDateEdit:
    field = QDateEdit()
    field.setCalendarPopup(True)
    field.setDisplayFormat("dd.MM.yyyy")
    field.setDateRange(QDate(1, 1, 1), QDate(9999, 12, 31))
    parsed = QDate.fromString(str(value), Qt.DateFormat.ISODate) if value else QDate()
    field.setDate(parsed if parsed.isValid() else QDate.currentDate())
    return field


def _iso(field: QDateEdit) -> str:
    return field.date().toString(Qt.DateFormat.ISODate)


def _line(value: Any = None, placeholder: str = "") -> QLineEdit:
    field = QLineEdit("" if value is None else str(value))
    field.setPlaceholderText(placeholder)
    return field


def _notes(value: str | None, height: int = 72) -> QPlainTextEdit:
    editor = QPlainTextEdit("" if value is None else str(value))
    editor.setMaximumHeight(height)
    return editor


def _checked_list(values: list[str], checked: list[str]) -> QListWidget:
    widget = QListWidget()
    _fill_checked_list(widget, values, checked)
    return widget


def _fill_checked_list(widget: QListWidget, values: list[str], checked: list[str]) -> None:
    widget.clear()
    for label in dict.fromkeys([*values, *checked]):
        item = QListWidgetItem(label, widget)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(CHECKED if label in checked else UNCHECKED)


def _checked(widget: QListWidget) -> list[str]:
    return [
        widget.item(i).text()
        for i in range(widget.count())
        if widget.item(i).checkState() == CHECKED
    ]


def _display(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:g}".replace(".", ",")
    return str(value)


def _decimal(text: str, label: str) -> float | None:
    text = text.strip().replace(",", ".")
    if not text:
        return None
    if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", text):
        raise ValueError(f"{label}. Введите неотрицательное число.")
    value = float(text)
    if value == float("inf"):
        raise ValueError(f"{label}. Слишком большое число.")
    return value


def _integer(text: str, label: str) -> int | None:
    text = text.strip()
    if not text:
        return None
    if not re.fullmatch(r"[0-9]+", text):
        raise ValueError(f"{label}. Введите целое неотрицательное число.")
    value = int(text)
    if value > 2_147_483_647:
        raise ValueError(f"{label}. Слишком большое число.")
    return value


def _time(text: str, label: str) -> str | None:
    text = text.strip()
    if not text:
        return None
    match = re.fullmatch(r"([0-9]{1,2}):([0-9]{2})", text)
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        raise ValueError(f"{label}. Введите время в формате ЧЧ:ММ.")
    return f"{int(match[1]):02}:{match[2]}"


def _table(headers: tuple[str, ...], *, editable: bool = False) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.setAlternatingRowColors(True)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    if not editable:
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setStretchLastSection(True)
    return table


def _show_error(parent: QWidget, error: Exception) -> None:
    QMessageBox.warning(parent, "Ошибка", str(error))


def _confirm(parent: QWidget, question: str) -> bool:
    dialog = QMessageBox(
        QMessageBox.Icon.Question,
        "Подтверждение",
        question,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        parent,
    )
    dialog.button(QMessageBox.StandardButton.Yes).setText("Удалить")
    dialog.button(QMessageBox.StandardButton.No).setText("Отмена")
    dialog.setDefaultButton(QMessageBox.StandardButton.No)
    dialog.setTextFormat(Qt.TextFormat.PlainText)
    return dialog.exec() == QMessageBox.StandardButton.Yes


def _dialog_buttons(save: str = "Сохранить") -> QDialogButtonBox:
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
    )
    buttons.button(QDialogButtonBox.StandardButton.Save).setText(save)
    buttons.button(QDialogButtonBox.StandardButton.Save).setProperty("role", "primary")
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
    return buttons


POUNDS_PER_KG = 2.2046226218487757


def _group_names(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(item.strip() for item in value if isinstance(item, str) and item.strip()))


def _import_exercises(value: object) -> list[Exercise]:
    if not isinstance(value, list):
        return []
    exercises = []
    for source in value:
        exercise = dict(source) if isinstance(source, dict) else {}
        sets = exercise.get("sets")
        exercise["sets"] = [
            entry if isinstance(entry, dict) else {} for entry in sets
        ] if isinstance(sets, list) else []
        exercises.append(exercise)
    return exercises


class WeightUnits:
    def __init__(self, repo: Repository) -> None:
        self.imperial = repo.get_setting("units", "metric") == "imperial"
        self.label = "фунты" if self.imperial else "кг"

    @staticmethod
    def format_value(value: Any, imperial: bool) -> str:
        if value is None:
            return ""
        if imperial and isinstance(value, (int, float)):
            return format(value * POUNDS_PER_KG, ".10g")
        return str(value)

    def format(self, value: Any) -> str:
        return self.format_value(value, self.imperial)

    def parse(self, raw: str, original: Any, label: str) -> float | None:
        if isinstance(original, (int, float)) and raw.strip() == self.format(original):
            return original
        value = _decimal(raw, label)
        if value is None:
            return None
        return value / POUNDS_PER_KG if self.imperial else value


def _set_label(exercise: Exercise, entry: SetEntry, units: WeightUnits) -> str:
    mode = weight_mode(exercise, entry)
    value = effective_weight(exercise, entry) if mode == "bar_plates" else entry.get("weight_kg")
    weight = units.format(value)
    label = f"{weight} {units.label}" if weight else "—"
    if mode in {"dumbbell_each", "added", "assisted"}:
        label += {"dumbbell_each": " каждая", "added": " доп.", "assisted": " противовес"}[mode]
    elif mode == "bodyweight":
        label = "свой вес"
    failure = " · отказ" if entry.get("failure") or entry.get("type") == "failure" else ""
    return f"{label} × {_display(entry.get('reps'))}{failure}"


class ExerciseDialog(QDialog):
    def __init__(
        self,
        repo: Repository,
        exercise: Exercise | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.repo = repo
        self.exercise = exercise or {}
        self.exercise_id: int | None = None
        self.units = WeightUnits(repo)
        self.setWindowTitle("Упражнение" if exercise else "Новое упражнение")
        self.setMinimumWidth(440)

        self.name = _line(self.exercise.get("name"))
        self.equipment = _combo(EQUIPMENT, self.exercise.get("equipment", "other"))
        self.load = _combo(LOAD_TYPES, self.exercise.get("load_type", "external"))
        self.bar = _line(self.units.format(self.exercise.get("bar_weight_kg")))
        self.description = _notes(self.exercise.get("description"), 112)
        self.muscle = QComboBox()
        self.additional = _checked_list([], self.exercise.get("additional_muscle_groups", []))
        self.additional.setMaximumHeight(150)
        self._refresh_groups(self.exercise.get("muscle_group"))

        form = QFormLayout()
        form.addRow("Название", self.name)
        form.addRow("Основная группа", self.muscle)
        form.addRow("Дополнительные группы", self.additional)
        form.addRow("", _button("Добавить группу…", self._add_group))
        form.addRow("Оборудование", self.equipment)
        form.addRow("Тип нагрузки", self.load)
        form.addRow(f"Вес грифа, {self.units.label}", self.bar)
        form.addRow("Описание", self.description)

        buttons = _dialog_buttons()
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)
        self.name.setFocus()

    def _refresh_groups(self, primary: str | None) -> None:
        groups = list(self.repo.muscle_groups())
        if primary and primary not in groups:
            groups.append(primary)
        self.muscle.clear()
        self.muscle.addItem("Не указана", None)
        for group in groups:
            self.muscle.addItem(group, group)
        _choose(self.muscle, primary)
        _fill_checked_list(self.additional, groups, _checked(self.additional))

    def _add_group(self) -> None:
        value, accepted = QInputDialog.getText(self, "Группа мышц", "Название категории")
        if not accepted or not value.strip():
            return
        try:
            self.repo.add_muscle_group(value.strip())
            self._refresh_groups(self.muscle.currentData())
        except (ValueError, RuntimeError, sqlite3.Error) as error:
            _show_error(self, error)

    def accept(self) -> None:
        name = self.name.text().strip()
        if not name:
            _show_error(self, ValueError("Введите название упражнения."))
            return
        primary = self.muscle.currentData()
        try:
            payload = dict(self.exercise)
            payload.update(
                name=name,
                equipment=self.equipment.currentData(),
                muscle_group=primary,
                additional_muscle_groups=[item for item in _checked(self.additional) if item != primary],
                load_type=self.load.currentData(),
                bar_weight_kg=self.units.parse(
                    self.bar.text(), self.exercise.get("bar_weight_kg"), "Вес грифа"
                ),
                description=self.description.toPlainText().strip(),
            )
            self.exercise_id = self.repo.save_exercise(payload)
        except (ValueError, RuntimeError, sqlite3.Error) as error:
            _show_error(self, error)
            return
        super().accept()


class ExercisePicker(QDialog):
    def __init__(
        self,
        repo: Repository,
        parent: QWidget,
        *,
        allow_create: bool,
    ) -> None:
        super().__init__(parent)
        self.repo = repo
        self.setWindowTitle("Выбрать упражнение")
        self.resize(550, 410)
        self.picked: Exercise | None = None
        self.search = _line(placeholder="Поиск по названию или оборудованию")
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda _item: self.accept())
        buttons = _dialog_buttons("Выбрать")
        self.choose_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.search.textChanged.connect(self.refresh)
        self.list.currentItemChanged.connect(self._selection)
        layout = QVBoxLayout(self)
        layout.addWidget(self.search)
        layout.addWidget(self.list)
        if allow_create:
            layout.addLayout(_toolbar(_button("Создать в библиотеке…", self._create)))
        layout.addWidget(buttons)
        self.refresh()

    def _selection(self, item: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        self.choose_button.setEnabled(item is not None)

    def refresh(self) -> None:
        text = self.search.text().strip().casefold()
        self.list.clear()
        for row in self.repo.list_exercises():
            equipment = EQUIPMENT.get(row.get("equipment", ""), "Другое")
            name = row["name"]
            group = row.get("muscle_group")
            label = f"{name} · {equipment}"
            if group:
                label += f" · {group}"
            if text not in label.casefold():
                continue
            item = QListWidgetItem(label, self.list)
            item.setData(ROLE, row)
        self.list.setCurrentRow(0)
        self.choose_button.setEnabled(self.list.currentItem() is not None)

    def _create(self) -> None:
        dialog = ExerciseDialog(self.repo, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.exercise_id is not None:
            self.picked = self.repo.get_exercise(dialog.exercise_id)
            super().accept()

    def accept(self) -> None:
        item = self.list.currentItem()
        if item is not None:
            self.picked = item.data(ROLE)
            super().accept()


class SetDetailsDialog(QDialog):
    def __init__(
        self,
        raw: dict[str, Any],
        units: WeightUnits,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Состав веса")
        self.setMinimumWidth(430)
        self.bar = _line(raw.get("bar_weight_kg"), "Неизвестен")
        self.plates = _line(raw.get("plates_weight_kg"), "Неизвестен")
        form = QFormLayout()
        form.addRow(f"Вес грифа, {units.label}", self.bar)
        form.addRow(f"Сумма блинов с обеих сторон, {units.label}", self.plates)
        form.addRow(QLabel("Для известного пустого грифа укажите вес блинов 0."))
        buttons = _dialog_buttons("Применить")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)


class WorkoutDialog(QDialog):
    def __init__(
        self,
        repo: Repository,
        workout: Workout | None = None,
        parent: QWidget | None = None,
        *,
        preview: bool = False,
        read_only: bool = False,
        resume: bool = True,
    ) -> None:
        super().__init__(parent)
        self.repo = repo
        self.preview = preview
        self.read_only = read_only
        self.units = WeightUnits(repo)
        self.result_workout: Workout | None = None
        self.workout = copy.deepcopy(workout or {})
        if preview:
            self.workout["exercises"] = _import_exercises(self.workout.get("exercises"))
        self.workout_id = None if preview else self.workout.get("id")
        saved_key = self.workout_id if self.workout_id is not None else "new"
        self.draft_key = f"draft_workout_{saved_key}"
        self.autosave_enabled = not preview and not read_only
        draft = self.repo.get_setting(self.draft_key) if self.autosave_enabled and resume else None
        if not isinstance(draft, dict):
            draft = {}
        # A previous draft records its own display units.
        self.draft_units = draft.get("units")
        self.raw_uses_pounds = self.units.imperial if self.draft_units is None else self.draft_units
        source = draft.get("header", self.workout)
        self.exercises: list[Exercise] = draft.get("exercises", self.workout.get("exercises", []))
        if self.raw_uses_pounds != self.units.imperial:
            for exercise in self.exercises:
                for entry in exercise.get("sets", []):
                    raw = entry.get("_draft_values") or {}
                    for field in ("weight_kg", "bar_weight_kg", "plates_weight_kg"):
                        if field in raw:
                            raw[field] = self._weight_raw(entry, field)
            self.raw_uses_pounds = self.units.imperial
        self.current_exercise = -1
        self.loading = True
        self.dirty = bool(draft)
        self.group_names = list(self.repo.muscle_groups())
        self.previous_workouts = self.repo.list_workouts()
        if read_only:
            title = "Просмотр тренировки"
        elif preview:
            title = "Исправление данных импорта"
        else:
            title = "Редактирование тренировки" if self.workout_id is not None else "Новая тренировка"
        self.setWindowTitle(title)
        self.resize(1150, 760)
        self.setMinimumSize(820, 625)

        self.date = _date_field(source.get("date"))
        raw_date = source.get("date")
        self.import_date_unset = preview and not QDate.fromString(
            str(raw_date), Qt.DateFormat.ISODate
        ).isValid()
        self.weekday_label = QLabel()
        self.name = _line(source.get("name"), "Название тренировки")
        self.start = _line(source.get("start_time"), "ЧЧ:ММ")
        self.end = _line(source.get("end_time"), "ЧЧ:ММ")
        self.minutes = _line(source.get("duration_minutes"), "Из времени начала и конца")
        self.notes = _notes(source.get("notes"), 56)
        self.groups = _checked_list(self.group_names, _group_names(source.get("muscle_groups")))
        self.groups.setMaximumHeight(105)
        self.duration_label = QLabel()

        header = QGridLayout()
        header.setColumnStretch(1, 2)
        header.setColumnStretch(3, 1)
        header.setColumnStretch(5, 1)
        header.setColumnStretch(6, 2)
        header.addWidget(QLabel("Название"), 0, 0)
        header.addWidget(self.name, 0, 1, 1, 5)
        header.addWidget(QLabel("Группы мышц"), 0, 6)
        header.addWidget(QLabel("Дата"), 1, 0)
        header.addWidget(self.date, 1, 1)
        header.addWidget(self.weekday_label, 1, 2, 1, 4)
        header.addWidget(self.groups, 1, 6, 3, 1)
        header.addWidget(QLabel("Начало"), 2, 0)
        header.addWidget(self.start, 2, 1)
        header.addWidget(QLabel("Конец"), 2, 2)
        header.addWidget(self.end, 2, 3)
        header.addWidget(QLabel("Минуты"), 2, 4)
        header.addWidget(self.minutes, 2, 5)
        header.addWidget(QLabel("Заметки"), 3, 0)
        header.addWidget(self.notes, 3, 1, 1, 5)
        header.addWidget(self.duration_label, 4, 1, 1, 5)
        if not read_only:
            header.addWidget(_button("Добавить группу…", self._add_group), 4, 6)

        self.exercise_list = QListWidget()
        self.exercise_list.currentRowChanged.connect(self._select_exercise)
        self.exercise_list.setMinimumWidth(178)
        self.exercise_list.setAccessibleName("Упражнения тренировки")
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(QLabel("Упражнения"))
        left_layout.addWidget(self.exercise_list, 1)
        if not read_only:
            add_label = "Добавить из библиотеки…" if preview else "Добавить упражнение…"
            left_layout.addWidget(_button(add_label, self._add_exercise))
            left_layout.addLayout(_toolbar(
                _button("Копия", self._copy_exercise),
                _button("Удалить", self._remove_exercise),
            ))
            left_layout.addLayout(_toolbar(
                _button("Выше", lambda: self._move_exercise(-1)),
                _button("Ниже", lambda: self._move_exercise(1)),
            ))

        self.exercise_title = QLabel()
        self.exercise_title.setWordWrap(True)
        self.exercise_title.setTextFormat(Qt.TextFormat.PlainText)
        self.exercise_title.setStyleSheet("font-weight: 600;")
        self.exercise_notes = _line(placeholder="Заметка к упражнению")
        self.prior_label = QLabel()
        self.prior_label.setWordWrap(True)
        self.prior_label.setTextFormat(Qt.TextFormat.PlainText)
        self.table = _table(
            ("№", f"Вес, {self.units.label}", "Повторы", "Тип", "Отказ", "Отдых, с",
             "Режим веса", "Комментарий"),
            editable=not read_only,
        )
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setMinimumWidth(480)
        self.table.setAccessibleName("Подходы выбранного упражнения")
        self.table.itemChanged.connect(self._mark_dirty)
        self.table.cellDoubleClicked.connect(self._maybe_open_set_details)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addWidget(self.exercise_title)
        if preview:
            right_layout.addLayout(_toolbar(
                _button("Сопоставить с библиотекой…", self._map_exercise),
                _button("Исправить название и поля…", self._edit_imported_exercise),
            ))
        right_layout.addWidget(self.exercise_notes)
        right_layout.addWidget(self.prior_label)
        right_layout.addWidget(self.table, 1)
        if not read_only:
            right_layout.addLayout(_toolbar(
                _button("Добавить подход", self._add_set, primary=True),
                _button("Копия", self._copy_set),
                _button("Удалить", self._remove_sets),
                _button("↑", lambda: self._move_set(-1)),
                _button("↓", lambda: self._move_set(1)),
            ))
            right_layout.addLayout(_toolbar(
                _button("Гриф и блины…", self._edit_set_details),
                _button("Массовый отдых…", self._bulk_rest),
            ))
        else:
            right_layout.addLayout(_toolbar(_button("Гриф и блины…", self._edit_set_details)))

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([200, 820])
        for index in range(splitter.count()):
            splitter.setCollapsible(index, False)

        layout = QVBoxLayout(self)
        layout.addLayout(header)
        layout.addWidget(splitter, 1)
        self.status = QLabel("Черновик восстановлен" if draft else "")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        if self.import_date_unset:
            shown = f"Дата в файле: {raw_date!s}. " if raw_date is not None else ""
            self.status.setText(shown + "Выберите дату тренировки в календаре.")
            self.date.dateChanged.connect(self._select_import_date)
            self.date.calendarWidget().clicked.connect(self._select_import_date)
        layout.addWidget(self.status)
        if read_only:
            for field in (self.date, self.groups):
                field.setEnabled(False)
            for field in (self.name, self.start, self.end, self.minutes, self.notes, self.exercise_notes):
                field.setReadOnly(True)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            buttons.button(QDialogButtonBox.StandardButton.Close).setText("Закрыть")
            buttons.rejected.connect(self.reject)
            stats = workout_stats(self.workout)
            if "volume" in stats:
                volume = _display(stats["volume"])
                if self.units.imperial and isinstance(stats["volume"], (int, float)):
                    volume = _display(round(stats["volume"] * POUNDS_PER_KG, 4))
                partial = " (известная часть)" if stats.get("incomplete_volume") else ""
                self.status.setText(
                    f"Рабочих подходов: {stats.get('working_sets', 0)}  ·  "
                    f"Разминка: {stats.get('warmup_sets', 0)}  ·  "
                    f"Объём: {volume} {self.units.label} × повторы{partial}"
                )
        else:
            buttons = _dialog_buttons("Применить к импорту" if preview else "Сохранить тренировку")
            if self.autosave_enabled:
                buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Закрыть")
                discard = buttons.addButton("Удалить черновик", QDialogButtonBox.ButtonRole.DestructiveRole)
                discard.clicked.connect(self._discard_draft)
            buttons.accepted.connect(self.accept)
            buttons.rejected.connect(self.reject)
            shortcut = QShortcut(QKeySequence.StandardKey.Save, self)
            shortcut.activated.connect(self.accept)
        layout.addWidget(buttons)

        self.autosave = QTimer(self)
        self.autosave.setSingleShot(True)
        self.autosave.setInterval(500)
        self.autosave.timeout.connect(self._save_draft)
        self.date.dateChanged.connect(self._update_date_labels)
        self.date.dateChanged.connect(self._mark_dirty)
        for field in (self.name, self.start, self.end, self.minutes, self.exercise_notes):
            field.textChanged.connect(self._mark_dirty)
        for field in (self.start, self.end, self.minutes):
            field.textChanged.connect(self._update_date_labels)
        self.notes.textChanged.connect(self._mark_dirty)
        self.groups.itemChanged.connect(self._mark_dirty)
        self.loading = False
        self._refresh_exercise_list(0)
        self._update_date_labels()
        self.name.setFocus()

    def _header(self) -> dict[str, Any]:
        return {
            "date": _iso(self.date),
            "name": self.name.text(),
            "start_time": self.start.text(),
            "end_time": self.end.text(),
            "duration_minutes": self.minutes.text(),
            "notes": self.notes.toPlainText(),
            "muscle_groups": _checked(self.groups),
        }

    def _select_import_date(self, *_args: Any) -> None:
        self.import_date_unset = False
        self.status.clear()

    def _update_date_labels(self) -> None:
        self.weekday_label.setText(weekday(_iso(self.date)))
        try:
            values = {
                "start_time": _time(self.start.text(), "Начало"),
                "end_time": _time(self.end.text(), "Конец"),
                "duration_minutes": _integer(self.minutes.text(), "Длительность"),
            }
            minutes = duration(values)
        except ValueError:
            minutes = None
        self.duration_label.setText("" if minutes is None else f"Длительность: {minutes} мин")
        if self.current_exercise >= 0:
            self._update_previous()

    def _mark_dirty(self, *_args: Any) -> None:
        if self.loading or not self.autosave_enabled:
            return
        self.dirty = True
        self.autosave.start()

    def _save_draft(self) -> None:
        if not self.autosave_enabled or not self.dirty:
            return
        self._capture_selected()
        draft = {"header": self._header(), "exercises": self.exercises, "units": self.units.imperial}
        try:
            self.repo.set_setting(self.draft_key, draft)
            self.status.setText("Черновик сохранён")
        except (ValueError, RuntimeError, sqlite3.Error) as error:
            self.status.setText(f"Ошибка сохранения черновика: {error}")

    def _discard_draft(self) -> None:
        if self.dirty and not _confirm(self, "Удалить черновик и закрыть редактор?"):
            return
        self.autosave.stop()
        try:
            self.repo.set_setting(self.draft_key, None)
        except (ValueError, RuntimeError, sqlite3.Error) as error:
            _show_error(self, error)
            return
        self.dirty = False
        super().reject()

    def reject(self) -> None:
        self.autosave.stop()
        self._save_draft()
        super().reject()

    def _add_group(self) -> None:
        value, accepted = QInputDialog.getText(self, "Группа мышц", "Название категории")
        value = value.strip()
        if not accepted or not value:
            return
        try:
            if self.preview:
                if value not in self.group_names:
                    self.group_names.append(value)
            else:
                self.repo.add_muscle_group(value)
                self.group_names = list(self.repo.muscle_groups())
            _fill_checked_list(self.groups, self.group_names, [*_checked(self.groups), value])
            self._mark_dirty()
        except (ValueError, RuntimeError, sqlite3.Error) as error:
            _show_error(self, error)

    def _refresh_exercise_list(self, row: int) -> None:
        self.exercise_list.blockSignals(True)
        self.exercise_list.clear()
        for index, exercise in enumerate(self.exercises, 1):
            name = exercise.get("name") or "Название не указано"
            QListWidgetItem(f"{index}. {name}", self.exercise_list)
        row = min(row, len(self.exercises) - 1)
        self.exercise_list.setCurrentRow(row)
        self.exercise_list.blockSignals(False)
        self.current_exercise = -1
        self._select_exercise(row)

    def _capture_selected(self) -> None:
        if self.current_exercise < 0 or self.loading:
            return
        exercise = self.exercises[self.current_exercise]
        if self.read_only:
            return
        exercise["sets"] = self._table_sets()
        exercise["notes"] = self.exercise_notes.text()

    def _select_exercise(self, row: int) -> None:
        self._capture_selected()
        self.current_exercise = row
        self.loading = True
        if row >= 0:
            exercise = self.exercises[row]
            suffix = ""
            if self.preview:
                suffix = " · Из библиотеки" if exercise.get("exercise_id") else " · Сопоставление по названию"
            equipment = EQUIPMENT.get(str(exercise.get("equipment")), "Оборудование не указано")
            self.exercise_title.setText(f"{exercise.get('name') or 'Название не указано'} · {equipment}{suffix}")
            self.exercise_notes.setText("" if exercise.get("notes") is None else str(exercise["notes"]))
            self.exercise_notes.setEnabled(True)
            self._load_sets(exercise.get("sets") or [])
            self._update_previous()
        else:
            self.exercise_title.setText("Добавьте упражнение, чтобы заполнить подходы.")
            self.exercise_notes.clear()
            self.exercise_notes.setEnabled(False)
            self.prior_label.clear()
            self._load_sets([])
        self.loading = False

    def _picker(self) -> Exercise | None:
        dialog = ExercisePicker(self.repo, self, allow_create=not self.preview)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return dialog.picked
        return None

    def _catalog_exercise(self, picked: Exercise) -> Exercise:
        return {
            "exercise_id": picked["id"],
            "name": picked["name"],
            "equipment": picked.get("equipment"),
            "muscle_group": picked.get("muscle_group"),
            "additional_muscle_groups": picked.get("additional_muscle_groups", []),
            "load_type": picked.get("load_type"),
            "bar_weight_kg": picked.get("bar_weight_kg"),
        }

    def _add_exercise(self) -> None:
        picked = self._picker()
        if picked is None:
            return
        self._capture_selected()
        exercise = self._catalog_exercise(picked)
        exercise["sets"] = []
        exercise["notes"] = ""
        self.exercises.append(exercise)
        groups = [*_checked(self.groups)]
        for group in [picked.get("muscle_group"), *picked.get("additional_muscle_groups", [])]:
            if group and group not in groups:
                groups.append(group)
        _fill_checked_list(self.groups, self.group_names, groups)
        self._refresh_exercise_list(len(self.exercises) - 1)
        self._mark_dirty()

    def _map_exercise(self) -> None:
        if self.current_exercise < 0:
            return
        picked = self._picker()
        if picked is None:
            return
        self._capture_selected()
        self.exercises[self.current_exercise].update(self._catalog_exercise(picked))
        self._refresh_exercise_list(self.current_exercise)

    def _edit_imported_exercise(self) -> None:
        if self.current_exercise < 0:
            return
        row = self.current_exercise
        exercise = self.exercises[row]
        dialog = QDialog(self)
        dialog.setWindowTitle("Упражнение из файла")
        dialog.setMinimumWidth(410)
        name = _line(exercise.get("name"))
        equipment = _combo(EQUIPMENT)
        equipment.insertItem(0, "Не указано", None)
        _choose(equipment, str(exercise.get("equipment")))
        load = _combo(LOAD_TYPES)
        load.insertItem(0, "Не указан", None)
        _choose(load, str(exercise.get("load_type")))
        muscle = _line(exercise.get("muscle_group"))
        extra = _line(", ".join(_group_names(exercise.get("additional_muscle_groups"))))
        bar = _line(self.units.format(exercise.get("bar_weight_kg")))
        form = QFormLayout()
        form.addRow("Название", name)
        form.addRow("Оборудование", equipment)
        form.addRow("Тип нагрузки", load)
        form.addRow("Основная группа", muscle)
        form.addRow("Дополнительные через запятую", extra)
        form.addRow(f"Вес грифа, {self.units.label}", bar)
        buttons = _dialog_buttons("Применить")
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addLayout(form)
        layout.addWidget(QLabel("После сохранения импорта упражнение сопоставляется по названию и оборудованию."))
        layout.addWidget(buttons)

        def apply() -> None:
            try:
                if not name.text().strip():
                    raise ValueError("Введите название упражнения.")
                bar_weight = self.units.parse(
                    bar.text(), exercise.get("bar_weight_kg"), "Вес грифа"
                )
            except ValueError as error:
                _show_error(dialog, error)
                return
            self._capture_selected()
            exercise.pop("exercise_id", None)
            exercise.update(
                name=name.text().strip(), equipment=equipment.currentData(), load_type=load.currentData(),
                muscle_group=muscle.text().strip() or None,
                additional_muscle_groups=_group_names(extra.text().split(",")),
                bar_weight_kg=bar_weight,
            )
            dialog.accept()

        buttons.accepted.connect(apply)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._refresh_exercise_list(row)

    def _copy_exercise(self) -> None:
        if self.current_exercise < 0:
            return
        self._capture_selected()
        row = self.current_exercise + 1
        self.exercises.insert(row, copy.deepcopy(self.exercises[row - 1]))
        self._refresh_exercise_list(row)
        self._mark_dirty()

    def _remove_exercise(self) -> None:
        if self.current_exercise < 0:
            return
        row = self.current_exercise
        del self.exercises[row]
        self._refresh_exercise_list(row)
        self._mark_dirty()

    def _move_exercise(self, offset: int) -> None:
        row = self.current_exercise
        target = row + offset
        if row < 0 or not 0 <= target < len(self.exercises):
            return
        self._capture_selected()
        self.exercises.insert(target, self.exercises.pop(row))
        self._refresh_exercise_list(target)
        self._mark_dirty()

    def _update_previous(self) -> None:
        exercise = self.exercises[self.current_exercise]
        exercise_id = exercise.get("exercise_id")
        if not exercise_id:
            self.prior_label.clear()
            return
        try:
            start = _time(self.start.text(), "Начало") or "23:59"
        except ValueError:
            start = "23:59"
        comparison = (_iso(self.date), start, self.workout_id or float("inf"))
        previous = []
        for workout in self.previous_workouts:
            if workout.get("id") == self.workout_id:
                continue
            key = (workout["date"], workout.get("start_time") or "", workout.get("id") or 0)
            if key >= comparison:
                continue
            for instance in workout.get("exercises", []):
                if instance.get("exercise_id") == exercise_id and instance.get("sets"):
                    previous.append((key, instance))
        if not previous:
            self.prior_label.setText("Предыдущих подходов нет")
            return
        key, instance = max(previous, key=lambda match: match[0])
        parts = [_set_label(instance, entry, self.units) for entry in instance["sets"]]
        short = " · ".join(parts[:7]) + (f" · ещё {len(parts) - 7}" if len(parts) > 7 else "")
        self.prior_label.setText(f"Предыдущее выполнение, {key[0]}  ·  {short}")
        self.prior_label.setToolTip("\n".join(parts))


    def _weight_raw(self, entry: SetEntry, field: str) -> str:
        pending = entry.get("_draft_values") or {}
        if field not in pending:
            return self.units.format(entry.get(field))
        raw = pending[field]
        if self.raw_uses_pounds == self.units.imperial:
            return raw
        original = entry.get(field)
        if raw.strip() == self.units.format_value(original, self.raw_uses_pounds):
            return self.units.format(original)
        try:
            value = _decimal(raw, "Вес")
        except ValueError:
            return raw
        if value is not None and self.raw_uses_pounds:
            value /= POUNDS_PER_KG
        return self.units.format(value)

    def _load_sets(self, entries: list[SetEntry], selected: int = -1) -> None:
        was_loading = self.loading
        self.loading = True
        self.table.clearContents()
        self.table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            raw = entry.get("_draft_values") or {}
            number = QTableWidgetItem(str(row + 1))
            number.setFlags(number.flags() & ~Qt.ItemFlag.ItemIsEditable)
            stored = {**entry, "_draft_values": {
                **raw,
                "bar_weight_kg": self._weight_raw(entry, "bar_weight_kg"),
                "plates_weight_kg": self._weight_raw(entry, "plates_weight_kg"),
            }}
            number.setData(ROLE, stored)
            bar_details = [
                f"Гриф: {_display(stored['_draft_values']['bar_weight_kg'] or None)} {self.units.label}",
                f"Блины: {_display(stored['_draft_values']['plates_weight_kg'] or None)} {self.units.label}",
            ]
            if not self.read_only:
                bar_details.append("Дважды щёлкните номер подхода, чтобы изменить веса.")
            number.setToolTip("\n".join(bar_details))
            self.table.setItem(row, 0, number)
            entered_weight = QTableWidgetItem(self._weight_raw(entry, "weight_kg"))
            if entry.get("weight_mode") == "bar_plates":
                entered_weight.setToolTip("\n".join(bar_details))
            self.table.setItem(row, 1, entered_weight)
            for column, key in ((2, "reps"), (5, "rest_seconds"), (7, "notes")):
                value = raw.get(key, entry.get(key))
                self.table.setItem(row, column, QTableWidgetItem("" if value is None else str(value)))
            kind = str(entry.get("type") or "working")
            if kind in {"drop_set", "dropset"}:
                kind = "drop"
            type_choice = _combo(SET_TYPES, kind)
            if kind not in SET_TYPES:
                type_choice.addItem(f"Неизвестный тип ({kind})", kind)
                _choose(type_choice, kind)
            type_choice.setAccessibleName(f"Тип подхода {row + 1}")
            type_choice.setEnabled(not self.read_only)
            type_choice.currentIndexChanged.connect(lambda _index, row=row: self._choice_changed(row))
            self.table.setCellWidget(row, 3, type_choice)

            failure = QTableWidgetItem()
            failure.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
            if not self.read_only:
                failure.setFlags(failure.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            failure.setCheckState(CHECKED if entry.get("failure") is True or kind == "failure" else UNCHECKED)
            self.table.setItem(row, 4, failure)

            mode_value = entry.get("weight_mode")
            if mode_value is not None:
                mode_value = str(mode_value)
            mode = _combo(WEIGHT_MODES)
            mode.insertItem(0, "По типу нагрузки", None)
            if mode_value is not None and mode_value not in WEIGHT_MODES:
                mode.addItem(f"Неизвестный режим ({mode_value})", mode_value)
            _choose(mode, mode_value)
            mode.setAccessibleName(f"Режим веса подхода {row + 1}")
            mode.setToolTip(
                "Для грифа и блинов укажите оба веса через кнопку под таблицей. "
                "Для собственного веса, дополнительного отягощения или противовеса выберите режим."
            )
            mode.setEnabled(not self.read_only)
            mode.currentIndexChanged.connect(lambda _index, row=row: self._choice_changed(row))
            self.table.setCellWidget(row, 6, mode)
        if selected >= 0 and entries:
            self.table.selectRow(min(selected, len(entries) - 1))
        self.loading = was_loading

    def _choice_changed(self, row: int) -> None:
        self.table.selectRow(row)
        self._mark_dirty()

    def _table_sets(self) -> list[SetEntry]:
        entries = []
        for row in range(self.table.rowCount()):
            stored = self.table.item(row, 0).data(ROLE)
            kind = self.table.cellWidget(row, 3).currentData()
            entries.append({
                **stored,
                "number": row + 1,
                "type": kind,
                "failure": self.table.item(row, 4).checkState() == CHECKED or kind == "failure",
                "weight_mode": self.table.cellWidget(row, 6).currentData(),
                "_draft_values": {
                    **stored["_draft_values"],
                    "weight_kg": self.table.item(row, 1).text(),
                    "reps": self.table.item(row, 2).text(),
                    "rest_seconds": self.table.item(row, 5).text(),
                    "notes": self.table.item(row, 7).text(),
                },
            })
        return entries

    def _selected_sets(self) -> list[int]:
        return sorted({model_index.row() for model_index in self.table.selectionModel().selectedIndexes()})

    def _set_row(self) -> int:
        selected = self._selected_sets()
        return selected[0] if selected else self.table.currentRow()

    def _update_sets(self, sets: list[SetEntry], row: int) -> None:
        self._load_sets(sets, row)
        self._mark_dirty()

    def _add_set(self) -> None:
        if self.current_exercise < 0:
            return
        sets = self._table_sets()
        exercise = self.exercises[self.current_exercise]
        mode = {"bodyweight": "bodyweight", "assisted": "assisted"}.get(exercise.get("load_type"))
        sets.append({
            "number": len(sets) + 1,
            "type": "working",
            "weight_mode": mode,
            "rest_seconds": self.repo.get_setting("rest_seconds"),
        })
        self._update_sets(sets, len(sets) - 1)
        self.table.setFocus()
        self.table.setCurrentCell(len(sets) - 1, 1)
        self.table.editItem(self.table.item(len(sets) - 1, 1))

    def _copy_set(self) -> None:
        row = self._set_row()
        if row < 0:
            return
        sets = self._table_sets()
        sets.insert(row + 1, copy.deepcopy(sets[row]))
        self._update_sets(sets, row + 1)

    def _remove_sets(self) -> None:
        selected = self._selected_sets()
        if not selected:
            return
        sets = [entry for row, entry in enumerate(self._table_sets()) if row not in selected]
        self._update_sets(sets, selected[0])

    def _move_set(self, offset: int) -> None:
        row = self._set_row()
        target = row + offset
        sets = self._table_sets()
        if row < 0 or not 0 <= target < len(sets):
            return
        sets.insert(target, sets.pop(row))
        self._update_sets(sets, target)

    def _maybe_open_set_details(self, row: int, column: int) -> None:
        if column == 0:
            self._open_set_details(row)

    def _edit_set_details(self) -> None:
        self._open_set_details(self._set_row())

    def _open_set_details(self, row: int) -> None:
        if row < 0:
            return
        sets = self._table_sets()
        entry = sets[row]
        dialog = SetDetailsDialog(entry["_draft_values"], self.units, self)
        if self.read_only:
            dialog.bar.setReadOnly(True)
            dialog.plates.setReadOnly(True)
        elif self.current_exercise >= 0:
            known = self.exercises[self.current_exercise].get("bar_weight_kg")
            if known is not None:
                dialog.bar.setPlaceholderText(f"В карточке: {self.units.format(known)} {self.units.label}")
        if dialog.exec() != QDialog.DialogCode.Accepted or self.read_only:
            return
        entry["_draft_values"].update(
            bar_weight_kg=dialog.bar.text(),
            plates_weight_kg=dialog.plates.text(),
        )
        entry["weight_mode"] = "bar_plates"
        self._update_sets(sets, row)

    def _bulk_rest(self) -> None:
        selected = self._selected_sets()
        count = self.table.rowCount()
        if not count:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Указать отдых")
        target = QComboBox()
        if selected and len(selected) != count:
            target.addItem(f"Выделенные подходы ({len(selected)})", selected)
        target.addItem(f"Все подходы упражнения ({count})", list(range(count)))
        seconds = _line(placeholder="Пусто — отдых неизвестен")
        form = QFormLayout()
        form.addRow("Применить к", target)
        form.addRow("Секунды после подхода", seconds)
        buttons = _dialog_buttons("Применить")
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addLayout(form)
        layout.addWidget(buttons)

        def apply() -> None:
            raw = seconds.text().strip()
            try:
                _integer(raw, "Отдых")
            except ValueError as error:
                _show_error(dialog, error)
                return
            for row in target.currentData():
                self.table.item(row, 5).setText(raw)
            dialog.accept()

        buttons.accepted.connect(apply)
        dialog.exec()

    def workout_payload(self) -> Workout:
        self._capture_selected()
        if self.import_date_unset:
            raise ValueError("Выберите дату тренировки в календаре.")
        header = self._header()
        name = header["name"].strip()
        if not name:
            raise ValueError("Введите название тренировки.")
        payload = dict(self.workout)
        payload.update(
            date=header["date"],
            name=name,
            muscle_groups=header["muscle_groups"],
            start_time=_time(header["start_time"], "Время начала"),
            end_time=_time(header["end_time"], "Время окончания"),
            duration_minutes=_integer(header["duration_minutes"], "Длительность"),
            notes=header["notes"],
        )
        exercises: list[Exercise] = []
        for source in self.exercises:
            exercise = dict(source)
            if not isinstance(exercise.get("name"), str) or not exercise["name"].strip():
                raise ValueError("Укажите название для каждого упражнения.")
            entries: list[SetEntry] = []
            for index, original in enumerate(exercise.get("sets") or [], 1):
                entry = dict(original)
                raw = entry.pop("_draft_values", {})
                prefix = f"{exercise['name']}, подход {index}"
                for field, label in (
                    ("weight_kg", "вес"), ("bar_weight_kg", "гриф"), ("plates_weight_kg", "блины"),
                ):
                    if field in raw:
                        entry[field] = self.units.parse(
                            self._weight_raw(original, field), entry.get(field), f"{prefix}, {label}"
                        )
                for field, label in (("reps", "повторения"), ("rest_seconds", "отдых")):
                    if field in raw:
                        entry[field] = _integer(raw[field], f"{prefix}, {label}")
                if "notes" in raw:
                    entry["notes"] = raw["notes"]
                entry["number"] = index
                entries.append(entry)
            exercise["sets"] = entries
            exercises.append(exercise)
        payload["exercises"] = exercises
        return payload

    def accept(self) -> None:
        if self.read_only:
            return super().accept()
        focused = self.focusWidget()
        if focused is not None:
            focused.clearFocus()
        try:
            payload = self.workout_payload()
            if not self.preview:
                payload["id"] = self.repo.save_workout(payload, draft_key=self.draft_key)
        except (ValueError, RuntimeError, sqlite3.Error) as error:
            _show_error(self, error)
            return
        self.autosave.stop()
        self.dirty = False
        self.result_workout = payload
        super().accept()


class WorkoutsPage(QWidget):
    changed = Signal()

    def __init__(self, repo: Repository, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.repo = repo
        self.units = WeightUnits(repo)
        self.search = _line(placeholder="Поиск по тренировкам")
        self.period = QCheckBox("За период")
        today = QDate.currentDate()
        self.start = _date_field(today.addMonths(-1).toString(Qt.DateFormat.ISODate))
        self.end = _date_field()
        self.muscle = QComboBox()
        self.exercise = QComboBox()
        self.exercise.setMinimumWidth(140)
        self.muscle.setAccessibleName("Фильтр по группе мышц")
        self.exercise.setAccessibleName("Фильтр по упражнению")
        self.table = _table(("Дата", "Тренировка", "Группы мышц", "Минуты", "Упражнения", "Подходы", "Объём"))
        self.table.doubleClicked.connect(lambda _index: self._view_selected())
        self.hint = QLabel()
        self.hint.setWordWrap(True)

        self.search.textChanged.connect(self._display_results)
        self.period.toggled.connect(self._display_results)
        self.start.dateChanged.connect(self._display_results)
        self.end.dateChanged.connect(self._display_results)
        self.muscle.currentIndexChanged.connect(self._display_results)
        self.exercise.currentIndexChanged.connect(self._display_results)

        layout = QVBoxLayout(self)
        layout.addWidget(label("Тренировки", "title"))
        layout.addLayout(_toolbar(
            _button("Новая тренировка", lambda: self.open_editor(), primary=True),
            _button("Копировать предыдущую", self._copy_previous),
        ))
        filters = QHBoxLayout()
        filters.addWidget(self.search, 1)
        for widget in (self.period, self.start, self.end, self.muscle, self.exercise):
            filters.addWidget(widget)
        layout.addLayout(filters)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.hint)
        layout.addLayout(_toolbar(
            _button("Открыть", self._view_selected),
            _button("Редактировать", self._edit_selected),
            _button("Копировать", self._copy_selected),
            _button("Удалить…", self._delete_selected),
        ))
        self.refresh()

    def refresh(self) -> None:
        self.units = WeightUnits(self.repo)
        self.workouts = self.repo.list_workouts()
        muscle = self.muscle.currentData()
        exercise_id = self.exercise.currentData()
        for combo in (self.muscle, self.exercise):
            combo.blockSignals(True)
            combo.clear()
        self.muscle.addItem("Все мышцы", None)
        for group in self.repo.muscle_groups():
            self.muscle.addItem(group, group)
        _choose(self.muscle, muscle)
        self.exercise.addItem("Все упражнения", None)
        for exercise in self.repo.list_exercises():
            equipment = EQUIPMENT.get(exercise.get("equipment"), "—")
            self.exercise.addItem(f"{exercise['name']} · {equipment}", exercise["id"])
        _choose(self.exercise, exercise_id)
        for combo in (self.muscle, self.exercise):
            combo.blockSignals(False)
        self._display_results()

    def _display_results(self, *_args: Any) -> None:
        old_selection = self._selected()
        self.table.setRowCount(0)
        use_period = self.period.isChecked()
        self.start.setEnabled(use_period)
        self.end.setEnabled(use_period)
        start, end = _iso(self.start), _iso(self.end)
        if use_period and start > end:
            self.hint.setText("Дата начала периода позже даты окончания.")
            return
        text = self.search.text().strip().casefold()
        muscle = self.muscle.currentData()
        exercise_id = self.exercise.currentData()
        matching = select_workouts(
            self.workouts, start if use_period else None, end if use_period else None,
            exercise_id, muscle,
        )
        for workout in matching:
            if text and text not in workout["name"].casefold():
                continue
            self._append_workout(workout, old_selection)
        if self.table.rowCount() and self.table.currentRow() < 0:
            self.table.selectRow(0)
        self.hint.setText("" if self.table.rowCount() else "По выбранным условиям тренировок нет.")

    def _append_workout(self, workout: Workout, old_selection: int | None) -> None:
        stats = workout_stats(workout)
        volume = stats.get("volume")
        factor = POUNDS_PER_KG if self.units.imperial else 1
        volume_label = number(
            volume * factor if volume is not None else None,
            partial=stats.get("incomplete_volume", False),
        )
        date_label = QDate.fromString(workout["date"], Qt.DateFormat.ISODate).toString("dd.MM.yyyy")
        if workout.get("start_time"):
            date_label += f"  {workout['start_time']}"
        values = (
            date_label,
            workout["name"],
            ", ".join(workout["muscle_groups"]) or "—",
            _display(duration(workout)),
            str(len(workout["exercises"])),
            str(sum(len(exercise["sets"]) for exercise in workout["exercises"])),
            volume_label,
        )
        row = self.table.rowCount()
        self.table.insertRow(row)
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            if column == 0:
                item.setData(ROLE, workout["id"])
            elif column == 6:
                suffix = ". * Известная часть" if stats.get("incomplete_volume") else ""
                item.setToolTip(f"Объём в {self.units.label} × повторы{suffix}")
            self.table.setItem(row, column, item)
        if workout["id"] == old_selection:
            self.table.selectRow(row)

    def _selected(self) -> int | None:
        item = self.table.item(self.table.currentRow(), 0)
        return item.data(ROLE) if item else None

    def open_editor(
        self,
        workout: Workout | int | None = None,
        *,
        copy: bool = False,
        date: date | str | None = None,
    ) -> bool:
        if isinstance(workout, int):
            workout = self.repo.get_workout(workout)
            if workout is None:
                _show_error(self, ValueError("Тренировка больше недоступна."))
                return False
        resume = not copy
        if copy and workout:
            workout = {
                **workout, "date": str(date or QDate.currentDate().toString(Qt.DateFormat.ISODate)),
                "start_time": None, "end_time": None, "duration_minutes": None,
            }
            workout.pop("id", None)
        elif workout is None and date:
            workout = {"date": str(date)}
        dialog = WorkoutDialog(self.repo, workout, self, resume=resume)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        self.refresh()
        if accepted:
            self.changed.emit()
        return accepted

    def _view_selected(self) -> None:
        selected = self._selected()
        workout = self.repo.get_workout(selected) if selected is not None else None
        if workout:
            WorkoutDialog(self.repo, workout, self, read_only=True).exec()

    def _edit_selected(self) -> None:
        selected = self._selected()
        if selected is not None:
            self.open_editor(selected)

    def _copy_selected(self) -> None:
        selected = self._selected()
        if selected is not None:
            self.open_editor(selected, copy=True)

    def _copy_previous(self) -> None:
        today = QDate.currentDate().toString(Qt.DateFormat.ISODate)
        workout = next((workout for workout in self.workouts if workout["date"] <= today), None)
        if workout:
            self.open_editor(workout, copy=True)
        else:
            _show_error(self, ValueError("Предыдущих тренировок пока нет."))

    def _delete_selected(self) -> None:
        selected = self._selected()
        if selected is None or not _confirm(self, "Удалить выбранную тренировку и все её подходы?"):
            return
        try:
            self.repo.delete_workout(selected)
            self.refresh()
            self.changed.emit()
        except (ValueError, RuntimeError, sqlite3.Error) as error:
            _show_error(self, error)


class ExercisesPage(QWidget):
    changed = Signal()

    def __init__(self, repo: Repository, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.repo = repo
        self.units = WeightUnits(repo)
        self.search = _line(placeholder="Название, мышцы или оборудование")
        self.equipment = _combo(EQUIPMENT)
        self.equipment.insertItem(0, "Всё оборудование", None)
        self.equipment.setCurrentIndex(0)
        self.table = _table(("Упражнение", "Оборудование", "Основная группа"))
        self.title = QLabel("Выберите упражнение")
        self.title.setStyleSheet("font-weight: 600;")
        self.description = QLabel()
        self.description.setWordWrap(True)
        self.description.setTextFormat(Qt.TextFormat.PlainText)
        self.history = _table(("Дата", "Тренировка", "Подходы", "Записанный вес × повторы"))
        self.history.doubleClicked.connect(lambda _index: self._open_workout())
        self.history_note = QLabel("Выберите строку истории, чтобы открыть тренировку.")
        self.history_note.setWordWrap(True)

        self.search.textChanged.connect(self._display_results)
        self.equipment.currentIndexChanged.connect(self._display_results)
        self.table.itemSelectionChanged.connect(self._display_history)
        self.table.doubleClicked.connect(lambda _index: self._edit())

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(self.table)
        left_layout.addLayout(_toolbar(
            _button("Редактировать", self._edit),
            _button("Удалить…", self._delete),
        ))
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addWidget(self.title)
        right_layout.addWidget(self.description)
        right_layout.addWidget(QLabel("История упражнения"))
        right_layout.addWidget(self.history, 1)
        right_layout.addWidget(self.history_note)
        right_layout.addLayout(_toolbar(_button("Открыть тренировку", self._open_workout)))

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([420, 660])
        for index in range(splitter.count()):
            splitter.setCollapsible(index, False)

        layout = QVBoxLayout(self)
        layout.addWidget(label("Упражнения", "title"))
        layout.addLayout(_toolbar(
            _button("Новое упражнение", self._create, primary=True),
            _button("Добавить группу мышц…", self._add_group),
        ))
        filter_row = QHBoxLayout()
        filter_row.addWidget(self.search, 1)
        filter_row.addWidget(self.equipment)
        layout.addLayout(filter_row)
        layout.addWidget(splitter, 1)
        self.refresh()

    def refresh(self) -> None:
        self.units = WeightUnits(self.repo)
        self.exercises = self.repo.list_exercises()
        self.workouts = self.repo.list_workouts()
        self._display_results()

    def _display_results(self, *_args: Any) -> None:
        current = self._selected()
        selected_id = current.get("id") if current else None
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        search = self.search.text().strip().casefold()
        equipment = self.equipment.currentData()
        for exercise in self.exercises:
            key = exercise.get("equipment")
            if equipment and key != equipment:
                continue
            label = EQUIPMENT.get(key, "—")
            query = " ".join(
                [exercise["name"], label, exercise.get("muscle_group") or "",
                 *(exercise.get("additional_muscle_groups") or [])]
            ).casefold()
            if search not in query:
                continue
            row = self.table.rowCount()
            self.table.insertRow(row)
            values = (exercise["name"], label, exercise.get("muscle_group") or "—")
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(ROLE, exercise)
                self.table.setItem(row, column, item)
            if exercise["id"] == selected_id:
                self.table.selectRow(row)
        if self.table.rowCount() and self.table.currentRow() < 0:
            self.table.selectRow(0)
        self.table.blockSignals(False)
        self._display_history()

    def _selected(self) -> Exercise | None:
        item = self.table.item(self.table.currentRow(), 0)
        return item.data(ROLE) if item else None

    def _display_history(self) -> None:
        self.history.setRowCount(0)
        exercise = self._selected()
        if exercise is None:
            self.title.setText("Упражнения не найдены")
            self.description.clear()
            return
        self.title.setText(exercise["name"])
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        categories = ", ".join(exercise.get("additional_muscle_groups") or []) or "—"
        load = LOAD_TYPES.get(exercise.get("load_type"), "—")
        bar = self.units.format(exercise.get("bar_weight_kg")) or "—"
        description = exercise.get("description") or ""
        self.description.setText(
            f"Тип нагрузки: {load}\nДополнительные группы: {categories}\n"
            f"Вес грифа: {bar} {self.units.label}"
            + ("\n\n" + description if description else "")
        )
        for workout in self.workouts:
            instances = [
                instance for instance in workout.get("exercises", [])
                if instance.get("exercise_id") == exercise["id"]
            ]
            if not instances:
                continue
            performance = [
                _set_label(instance, entry, self.units)
                for instance in instances for entry in instance.get("sets", [])
            ]
            compact = " · ".join(performance[:5])
            if len(performance) > 5:
                compact += f" · ещё {len(performance) - 5}"
            row = self.history.rowCount()
            self.history.insertRow(row)
            values = (workout["date"], workout["name"], str(len(performance)), compact or "—")
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(ROLE, workout["id"])
                if column == 3:
                    item.setToolTip("\n".join(performance))
                self.history.setItem(row, column, item)
        if self.history.rowCount():
            self.history.selectRow(0)

    def _open_workout(self) -> None:
        item = self.history.item(self.history.currentRow(), 0)
        workout = self.repo.get_workout(item.data(ROLE)) if item else None
        if workout:
            WorkoutDialog(self.repo, workout, self, read_only=True).exec()

    def _create(self) -> None:
        self._show_exercise()

    def _edit(self) -> None:
        exercise = self._selected()
        if exercise is not None:
            self._show_exercise(exercise)

    def _show_exercise(self, exercise: Exercise | None = None) -> None:
        dialog = ExerciseDialog(self.repo, exercise, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
            self.changed.emit()

    def _delete(self) -> None:
        exercise = self._selected()
        if not exercise or not _confirm(self, f"Удалить «{exercise['name']}» из библиотеки?"):
            return
        try:
            self.repo.delete_exercise(exercise["id"])
            self.refresh()
            self.changed.emit()
        except (ValueError, RuntimeError, sqlite3.Error) as error:
            _show_error(self, error)

    def _add_group(self) -> None:
        value, accepted = QInputDialog.getText(self, "Группа мышц", "Название категории")
        if not accepted or not value.strip():
            return
        try:
            self.repo.add_muscle_group(value.strip())
            self.changed.emit()
            QMessageBox.information(self, "Группы мышц", f"Добавлена группа «{value.strip()}».")
        except (ValueError, RuntimeError, sqlite3.Error) as error:
            _show_error(self, error)
