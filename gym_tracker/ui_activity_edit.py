from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit, QMessageBox,
    QPlainTextEdit, QScrollArea, QSplitter, QVBoxLayout, QWidget,
)

from .activity import ACTIVITY_TYPES, CALORIE_KINDS, INTENSITIES, RIDE_TYPES, ActivityRepository
from .energy import EnergyStore
from .models import iso_time, parse_number, required_name
from .nutrition import STATUS_LABELS, NutritionStore, validate_nutrition
from .ui_common import button, date_edit, date_value, error_dialog, fill_table, label, table


ESTIMATE_FIELDS = (
    ("met_override", "MET вручную", False),
    ("calories_kcal", "Внешняя оценка, ккал", False),
    ("calories_min_kcal", "Нижняя оценка, ккал", False),
    ("calories_max_kcal", "Верхняя оценка, ккал", False),
)
NUTRITION_FIELDS = (
    ("calories_kcal", "Калории, ккал"),
    ("protein_g", "Белки, г"),
    ("fat_g", "Жиры, г"),
    ("carbs_g", "Углеводы, г"),
)
RIDE_FIELDS = (
    ("distance_km", "Дистанция, км", False),
    ("average_speed_kmh", "Средняя скорость, км/ч", False),
    ("max_speed_kmh", "Максимальная скорость, км/ч", False),
    ("elevation_gain_m", "Набор высоты, м", False),
    ("elevation_loss_m", "Сброс высоты, м", False),
)
PHYSICAL_FIELDS = (
    ("average_hr_bpm", "Средний пульс, уд/мин", True),
    ("max_hr_bpm", "Максимальный пульс, уд/мин", True),
    ("weight_kg", "Вес во время активности, кг", False),
)
DURATIONS = (
    ("duration_seconds", "Общая длительность"),
    ("moving_seconds", "Время движения"),
    ("stopped_seconds", "Время остановок"),
)
ACTIVITY_PROFILE_LEVELS = {
    "sedentary": "Преимущественно сидячий день", "light": "Лёгкая повседневная активность",
    "moderate": "Умеренная повседневная активность", "high": "Высокая повседневная активность",
}
GOALS = {
    "fat_loss": "Снижение жировой массы", "recomposition": "Рекомпозиция",
    "maintenance": "Поддержание веса", "muscle_gain": "Набор мышечной массы",
}


def decimal(field: QLineEdit, caption: str, integer: bool = False) -> int | float | None:
    raw = field.text().strip()
    if not raw:
        return None
    try:
        value = float(raw.replace(",", "."))
    except ValueError as exc:
        raise ValueError(f"{caption}: введите число.") from exc
    return parse_number(value, caption, integer=integer)


def duration_text(value: int | None) -> str:
    if value is None:
        return "—"
    hours, seconds = divmod(int(value), 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def parse_duration(raw: str) -> int | None:
    value = raw.strip()
    if not value:
        return None
    parts = value.split(":")
    if len(parts) == 1:
        if parts[0].isdecimal() and len(parts[0]) <= 7:
            return int(parts[0]) * 60
    elif 2 <= len(parts) <= 3 and all(part.isdecimal() and len(part) <= 6 for part in parts):
        hours, minutes, seconds = (int(part) for part in (parts + ["0"])[:3])
        if minutes < 60 and seconds < 60:
            return hours * 3600 + minutes * 60 + seconds
    raise ValueError("Длительность задаётся целыми минутами или в виде ЧЧ:ММ:СС.")


def edit_text(value: object, placeholder: str | None = None) -> QLineEdit:
    widget = QLineEdit("" if value is None else str(value))
    if placeholder is not None:
        widget.setPlaceholderText(placeholder)
    return widget


def long_text(value: object, height: int = 62) -> QPlainTextEdit:
    widget = QPlainTextEdit("" if value is None else str(value))
    widget.setFixedHeight(height)
    return widget


def picker(choices: Mapping, selected=None, *, optional: bool = False) -> QComboBox:
    widget = QComboBox()
    if optional:
        widget.addItem("Не указано", None)
    for code, text in choices.items():
        widget.addItem(str(text), code)
    widget.setCurrentIndex(max(0, widget.findData(selected)))
    return widget


def dialog_controls(dialog: QDialog, layout: QVBoxLayout, accept: Callable, text: str) -> None:
    actions = QHBoxLayout()
    actions.addStretch()
    actions.addWidget(button("Отмена", dialog.reject))
    actions.addWidget(button(text, lambda: error_dialog(dialog, accept), primary=True))
    layout.addLayout(actions)


def section(form: QFormLayout, text: str) -> None:
    form.addRow(label(text, "section"))


class EstimateFields:
    def __init__(self, form: QFormLayout, row: dict):
        self.intensity = picker(INTENSITIES, row.get("intensity"), optional=True)
        form.addRow("Интенсивность", self.intensity)
        self.numbers = {}
        for key, caption, integer in ESTIMATE_FIELDS:
            widget = edit_text(row.get(key))
            self.numbers[key] = (widget, caption, integer)
            if key == "calories_kcal":
                section(form, "Оценка из внешнего источника")
            form.addRow(caption, widget)
        self.kind = picker(CALORIE_KINDS, row.get("calories_kind"), optional=True)
        form.addRow("Вид калорий", self.kind)
        self.texts = {}
        for key, caption in (
            ("calories_source", "Источник"), ("calories_method", "Метод"), ("calories_assumptions", "Допущения"),
        ):
            self.texts[key] = edit_text(row.get(key))
            form.addRow(caption, self.texts[key])

    def values(self) -> dict:
        return {
            "intensity": self.intensity.currentData(),
            "calories_kind": self.kind.currentData(),
            **{key: decimal(field, caption, integer) for key, (field, caption, integer) in self.numbers.items()},
            **{key: field.text().strip() or None for key, field in self.texts.items()},
        }


class ActivityEditor(QDialog):
    def __init__(
        self, store: ActivityRepository, selected_day: str, row: dict | None = None, parent=None,
        *, preview: bool = False, attachment: Path | None = None,
    ):
        super().__init__(parent)
        self.store, self.row = store, row or {}
        self.preview = preview
        self.attachment = attachment
        self.remove_attachment = False
        self.result_row = None
        self.setWindowTitle("Уточнить активность" if preview else "Активность")
        self.resize(625, 710)
        layout = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        box = QWidget()
        form = QFormLayout(box)
        self.day = date_edit(self.row.get("date") or selected_day)
        self.name = edit_text(self.row.get("name"))
        self.kind = picker({key: value for key, value in ACTIVITY_TYPES.items() if key != "strength"},
                           self.row.get("type") or "cycling")
        self.ride_type = picker(RIDE_TYPES, self.row.get("ride_type"), optional=True)
        self.route = edit_text(self.row.get("route"))
        self.start = edit_text(self.row.get("start_time"), "ЧЧ:ММ")
        self.end = edit_text(self.row.get("end_time"), "ЧЧ:ММ")
        self.notes = long_text(self.row.get("notes"))
        self.require_date = QCheckBox("Подтверждаю дату вручную")
        if preview and not self.row.get("date"):
            form.addRow("В файле нет даты", self.require_date)
        for caption, widget in (("Дата", self.day), ("Название", self.name), ("Тип активности", self.kind),
                                ("Тип поездки", self.ride_type), ("Маршрут", self.route),
                                ("Начало", self.start), ("Окончание", self.end)):
            form.addRow(caption, widget)
        self.durations = {}
        for key, caption in DURATIONS:
            initial = self.row.get(key)
            field = edit_text(duration_text(initial) if initial is not None else None, "ЧЧ:ММ:СС или целые минуты")
            self.durations[key] = field
            form.addRow(caption, field)
        self.numbers = {}
        section(form, "Показатели")
        for key, caption, integer in (*RIDE_FIELDS, *PHYSICAL_FIELDS):
            field = edit_text(self.row.get(key))
            self.numbers[key] = (field, caption, integer)
            form.addRow(caption, field)
        section(form, "Расход энергии")
        self.estimate = EstimateFields(form, self.row)
        form.addRow("Комментарии", self.notes)
        if self.row.get("data_source") or self.row.get("data_quality"):
            provenance = label("\n".join(str(self.row[key]) for key in ("data_source", "data_quality") if self.row.get(key)),
                               "muted")
            provenance.setWordWrap(True)
            form.addRow("Данные импорта", provenance)
        if not preview:
            self.attachment_caption = label(self.attachment.name if self.attachment else "—", "muted")
            self.attachment_caption.setWordWrap(True)
            original = None
            if attachment is None and self.row.get("id"):
                original = self.store.get_attachment(self.row["id"])
                if original:
                    self.attachment_caption.setText(original[0])
            attachment_row = QVBoxLayout()
            attachment_row.addWidget(self.attachment_caption)
            attachment_row.addWidget(button("Прикрепить HTML…", self._choose_attachment), 0, Qt.AlignmentFlag.AlignLeft)
            if original:
                attachment_row.addWidget(button("Убрать вложение", self._remove_attachment), 0, Qt.AlignmentFlag.AlignLeft)
            form.addRow("HTML-оригинал", attachment_row)
        scroll.setWidget(box)
        layout.addWidget(scroll, 1)
        dialog_controls(self, layout, self._save, "Применить" if preview else "Сохранить")
        self.kind.currentIndexChanged.connect(self._visibility)
        self._visibility()

    def _visibility(self) -> None:
        bicycle = self.kind.currentData() in {"cycling", "courier"}
        self.ride_type.setEnabled(bicycle)

    def _choose_attachment(self) -> None:
        value, _ = QFileDialog.getOpenFileName(self, "Прикрепить оригинал отчёта", "", "HTML (*.html *.htm)")
        if value:
            self.attachment = Path(value)
            self.remove_attachment = False
            self.attachment_caption.setText(self.attachment.name)

    def _remove_attachment(self) -> None:
        self.attachment = None
        self.remove_attachment = True
        self.attachment_caption.setText("Будет убрано при сохранении")

    def _save(self) -> None:
        if self.preview and not self.row.get("date") and not self.require_date.isChecked():
            raise ValueError("Укажите и подтвердите дату поездки.")
        kind = self.kind.currentData()
        row = {
            **self.row, "date": date_value(self.day), "name": required_name(self.name.text()), "type": kind,
            "ride_type": self.ride_type.currentData() if kind in {"cycling", "courier"} else None,
            "route": self.route.text().strip() or None,
            "start_time": iso_time(self.start.text().strip()) if self.start.text().strip() else None,
            "end_time": iso_time(self.end.text().strip()) if self.end.text().strip() else None,
            "notes": self.notes.toPlainText().strip() or None,
            **{key: parse_duration(field.text()) for key, field in self.durations.items()},
            **{key: decimal(field, caption, integer) for key, (field, caption, integer) in self.numbers.items()},
            **self.estimate.values(),
        }
        if not self.preview:
            row["id"] = self.store.save_activity(row, attachment=self.attachment, remove_attachment=self.remove_attachment)
        self.result_row = row
        self.accept()


class NutritionEditor(QDialog):
    def __init__(
        self, store: NutritionStore, day: str, row: dict | None = None, parent=None, *, preview: bool = False,
    ):
        super().__init__(parent)
        self.store, self.row, self.preview = store, row or {}, preview
        self.result_row = None
        self.setWindowTitle("Дневные итоги питания")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.day = date_edit(self.row.get("date") or day)
        self.day.setEnabled(preview)
        self.status = picker(STATUS_LABELS, self.row.get("status", "draft"))
        form.addRow("Дата", self.day)
        form.addRow("Статус", self.status)
        self.fields = {}
        for key, caption in NUTRITION_FIELDS:
            self.fields[key] = edit_text(self.row.get(key))
            form.addRow(caption, self.fields[key])
        self.notes = long_text(self.row.get("notes"))
        form.addRow("Комментарий", self.notes)
        layout.addLayout(form)
        dialog_controls(self, layout, self._save, "Применить" if preview else "Сохранить")

    def _save(self) -> None:
        row = {
            **self.row, "date": date_value(self.day), "status": self.status.currentData(),
            "notes": self.notes.toPlainText().strip() or None,
            **{key: decimal(self.fields[key], caption) for key, caption in NUTRITION_FIELDS},
        }
        preview = validate_nutrition([row])
        if preview.errors:
            raise ValueError("\n".join(preview.errors))
        if not self.preview:
            self.store.save_day(row)
        self.result_row = row
        self.accept()


class StrengthEstimateDialog(QDialog):
    def __init__(self, store: EnergyStore, workout: dict, parent=None):
        super().__init__(parent)
        self.store, self.identity = store, workout["id"]
        row = store.get_workout(self.identity) or {}
        self.setWindowTitle("Расход силовой тренировки")
        self.setMinimumWidth(490)
        layout = QVBoxLayout(self)
        layout.addWidget(label(workout["name"], "section"))
        form = QFormLayout()
        self.estimate = EstimateFields(form, row)
        self.notes = long_text(row.get("notes"))
        form.addRow("Комментарий", self.notes)
        layout.addLayout(form)
        if row:
            layout.addWidget(button("Сбросить ручную оценку", lambda: error_dialog(self, self._reset)), 0,
                             Qt.AlignmentFlag.AlignLeft)
        dialog_controls(self, layout, self._save, "Сохранить")

    def _save(self) -> None:
        self.store.save_workout(self.identity, {**self.estimate.values(), "notes": self.notes.toPlainText().strip() or None})
        self.accept()

    def _reset(self) -> None:
        if QMessageBox.question(self, "Сбросить ручную оценку?", "Данные силовой тренировки сохранятся.",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.store.delete_workout(self.identity)
            self.accept()


class EnergyProfileDialog(QDialog):
    def __init__(self, repo, parent=None):
        super().__init__(parent)
        self.repo = repo
        self.setWindowTitle("Профиль расхода и цели")
        self.setMinimumWidth(510)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.choices = {
            "energy_sex": picker({"male": "Мужской", "female": "Женский"}, repo.get_setting("energy_sex"), optional=True),
            "routine_activity": picker(ACTIVITY_PROFILE_LEVELS, repo.get_setting("routine_activity"), optional=True),
            "nutrition_goal": picker(GOALS, repo.get_setting("nutrition_goal"), optional=True),
        }
        form.addRow("Пол для расчёта", self.choices["energy_sex"])
        specs = (
            ("age", "Возраст", True), ("height_cm", "Рост, см", False), ("weight_kg", "Вес профиля, кг", False),
            ("target_calories_kcal", "Постоянная цель, ккал", False),
            ("target_protein_g", "Постоянная цель белка, г", False),
            ("target_fat_g", "Постоянная цель жиров, г", False),
            ("target_carbs_g", "Постоянная цель углеводов, г", False),
            ("activity_allowance_percent", "Доля активных калорий в ориентире, %", False),
        )
        self.fields = {}
        for key, caption, integer in specs:
            if key == "target_calories_kcal":
                form.addRow("Обычный день без учтённых нагрузок", self.choices["routine_activity"])
                section(form, "Постоянные цели")
                form.addRow("Цель пользователя", self.choices["nutrition_goal"])
            elif key == "activity_allowance_percent":
                section(form, "Дополнительный ориентир")
            field = edit_text(repo.get_setting(key))
            self.fields[key] = (field, caption, integer)
            form.addRow(caption, field)
        layout.addLayout(form)
        explain = label("Процент задаёт отдельный ориентир на дни с нагрузкой. Постоянные цели остаются заданными вами.",
                        "muted")
        explain.setWordWrap(True)
        layout.addWidget(explain)
        dialog_controls(self, layout, self._save, "Сохранить")

    def _save(self) -> None:
        values = {key: decimal(widget, caption, integer) for key, (widget, caption, integer) in self.fields.items()}
        for key in ("age", "height_cm", "weight_kg"):
            if values[key] is not None and values[key] <= 0:
                raise ValueError("Возраст, рост и вес должны быть больше нуля.")
        if values["activity_allowance_percent"] is not None and values["activity_allowance_percent"] > 100:
            raise ValueError("Доля активных калорий должна быть от 0 до 100%.")
        values.update({key: widget.currentData() for key, widget in self.choices.items()})
        self.repo.set_settings(values)
        self.accept()


class BatchPreviewDialog(QDialog):
    def __init__(
        self, title: str, document: object, *, diagnostics: list[str], warnings: list[str],
        records: list[dict], validator: Callable, edit: Callable, conflicts: Callable,
        render: Callable, commit: Callable, parent=None, source_json: Path | None = None,
        initial_warnings: list[str] | None = None, can_edit_invalid: Callable | None = None,
    ):
        super().__init__(parent)
        self.document, self.records = document, records
        self.diagnostics, self.warnings = diagnostics, warnings
        self.initial_warnings = initial_warnings or []
        self.validator, self.edit, self.conflicts, self.render, self.commit = validator, edit, conflicts, render, commit
        self.source_json = source_json
        self.can_edit_invalid = can_edit_invalid
        self.saved = False
        self.setWindowTitle(title)
        self.resize(815, 555)
        layout = QVBoxLayout(self)
        split = QSplitter(Qt.Orientation.Vertical)
        self.grid = table(("Дата", "Запись", "Значения", "Проверка"))
        self.messages = QPlainTextEdit()
        self.messages.setReadOnly(True)
        split.addWidget(self.grid)
        split.addWidget(self.messages)
        split.setSizes([280, 180])
        layout.addWidget(split)
        actions = QHBoxLayout()
        self.edit_row = button("Редактировать выбранную…", self._edit)
        actions.addWidget(self.edit_row)
        actions.addWidget(button("Править исходные поля…", self._raw))
        actions.addStretch()
        actions.addWidget(button("Отмена", self.reject))
        self.save = button("Подтвердить импорт…", lambda: error_dialog(self, self._save), primary=True)
        actions.addWidget(self.save)
        layout.addLayout(actions)
        self.grid.cellDoubleClicked.connect(lambda *_: self._edit())
        self.grid.itemSelectionChanged.connect(self._selection)
        self._refresh()

    def _refresh(self) -> None:
        conflicts = self.conflicts(self.records) if not self.diagnostics else set()
        fill_table(self.grid, (
            (*self.render(row), "Совпадение" if index in conflicts else "Ожидает проверки")
            for index, row in enumerate(self.records)
        ))
        messages = list(self.diagnostics) + list(dict.fromkeys([*self.initial_warnings, *self.warnings]))
        if conflicts:
            messages.append(f"Возможные совпадения с журналом или внутри файла: {len(conflicts)}.")
        self.messages.setPlainText("\n".join(messages) or "Формат проверен. Просмотрите значения перед сохранением.")
        self._selection()
        self.save.setEnabled(bool(self.records) and not self.diagnostics)

    def _replace(self, document: object) -> None:
        self.document, self.records, self.diagnostics, self.warnings = self.validator(document)
        self._refresh()

    def _can_edit(self, index: int) -> bool:
        return 0 <= index < len(self.records) and (
            not self.diagnostics or bool(self.can_edit_invalid and self.can_edit_invalid(self.records[index]))
        )

    def _selection(self) -> None:
        self.edit_row.setEnabled(self._can_edit(self.grid.currentRow()))

    def _edit(self) -> None:
        index = self.grid.currentRow()
        if not self._can_edit(index):
            return
        updated = self.edit(self.records[index], self)
        if updated is not None:
            rows = list(self.records)
            rows[index] = updated
            self._replace(rows)

    def _raw(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Исходные поля импорта")
        dialog.resize(700, 500)
        layout = QVBoxLayout(dialog)
        initial = json.dumps(self.document, ensure_ascii=False, indent=2)
        if not self.records and self.source_json is not None:
            try:
                initial = self.source_json.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError):
                pass
        editor = QPlainTextEdit(initial)
        layout.addWidget(editor)

        def apply() -> None:
            try:
                document = json.loads(editor.toPlainText())
            except ValueError as exc:
                raise ValueError(f"Ошибка JSON: {exc}") from exc
            self._replace(document)
            dialog.accept()

        dialog_controls(dialog, layout, apply, "Проверить поля")
        dialog.exec()

    def _save(self) -> None:
        if not self.diagnostics and self.commit(self.records, self.conflicts(self.records), self):
            self.saved = True
            self.accept()
