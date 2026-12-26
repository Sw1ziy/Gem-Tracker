from __future__ import annotations

import json
from calendar import monthrange
from collections import Counter
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QSplitter, QVBoxLayout, QWidget,
)

from .analytics import period_stats, select_workouts, within
from .complex_reports import export_complex_report
from .exchange import ImportPreview, ReportPhoto, export_report, read_import, validate_import, write_import_template
from .files import PHOTO_ANGLES
from .models import EQUIPMENT
from .ui_common import (
    PeriodFields, button, card, date_edit, date_value, datestr, error_dialog,
    fill_table, folder_start, label, table,
)
from .ui_workouts import WorkoutDialog


def workout_key(item: dict) -> tuple[str, str] | None:
    name, day = item.get("name"), item.get("date")
    if isinstance(name, str) and name.strip() and isinstance(day, str):
        return day, " ".join(name.split()).casefold()
    return None


def portable_document(document: dict) -> dict:
    """IDs in a file belong to its source profile. A mapping chosen in the editor is local."""
    result = deepcopy(document)
    rows = result.get("workouts")
    if not isinstance(rows, list):
        return result
    for workout in rows:
        if not isinstance(workout, dict):
            continue
        workout.pop("id", None)
        exercises = workout.get("exercises")
        if isinstance(exercises, list):
            for exercise in exercises:
                if isinstance(exercise, dict):
                    exercise.pop("exercise_id", None)
    return result


class ImportDialog(QDialog):
    def __init__(self, repo, path: Path, preview: ImportPreview, parent=None):
        super().__init__(parent)
        self.repo, self.path = repo, path
        self.preview = preview
        self.source_warnings = preview.warnings if path.suffix.casefold() != ".json" else []
        self.count = 0
        self.setWindowTitle("Проверка импорта")
        self.resize(930, 640)
        layout = QVBoxLayout(self)
        layout.addWidget(label(path.name, "section"))
        split = QSplitter(Qt.Orientation.Vertical)
        self.rows = table(("Дата", "Тренировка", "Упражнения", "Проверка"))
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        split.addWidget(self.rows)
        split.addWidget(self.details)
        split.setSizes([280, 250])
        layout.addWidget(split, 1)
        controls = QHBoxLayout()
        self.edit_row = button("Редактировать тренировку…", self._edit_workout)
        controls.addWidget(self.edit_row)
        controls.addWidget(button("Править JSON…", self._edit_json))
        controls.addStretch()
        controls.addWidget(button("Отмена", self.reject))
        self.commit = button("Проверить и сохранить…", lambda: error_dialog(self, self._commit), primary=True)
        controls.addWidget(self.commit)
        layout.addLayout(controls)
        self.rows.cellDoubleClicked.connect(lambda *_: self._edit_workout())
        self.rows.itemSelectionChanged.connect(self._selection)
        self._refresh()

    def _duplicates(self) -> set[tuple[str, str]]:
        stored = {workout_key(item) for item in self.repo.list_workouts()}
        keys = Counter(workout_key(item) for item in self.preview.workouts)
        return {key for key, count in keys.items() if key is not None and (key in stored or count > 1)}

    def _refresh(self) -> None:
        duplicates = self._duplicates()
        fill_table(self.rows, (
            (item.get("date") or "—", item.get("name") or "—",
             len(item["exercises"]) if isinstance(item.get("exercises"), list) else "—",
             "Возможный дубликат" if workout_key(item) in duplicates else "Ожидает подтверждения")
            for item in self.preview.workouts
        ))
        self.commit.setEnabled(bool(self.preview.workouts) and not self.preview.errors)
        self._selection()

    def _current(self):
        index = self.rows.currentRow()
        rows = self.preview.workouts
        return rows[index] if 0 <= index < len(rows) else None

    def _selection(self) -> None:
        item = self._current()
        self.edit_row.setEnabled(item is not None and not self.preview.errors)
        lines = []
        if self.preview.errors:
            lines += ["Ошибки схемы. Исправьте их в редакторе JSON.", *self.preview.errors, ""]
        warnings = list(dict.fromkeys([*self.source_warnings, *self.preview.warnings]))
        if warnings:
            lines += ["Неизвестные поля. Их значения показаны ниже. Эти поля не сохраняются.", *warnings, ""]
        if self._duplicates():
            lines.append("Совпали дата и название с историей или другой записью в файле. Сохранение создаст отдельные тренировки.")
        if item and isinstance(item.get("exercises"), list):
            library = self.repo.list_exercises()
            lines.append("Упражнения выбранной тренировки")
            for entry in item["exercises"]:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("name") or "Без названия")
                equipment = entry.get("equipment")
                mapped = next((row for row in library if row["id"] == entry.get("exercise_id")), None)
                if mapped is None:
                    mapped = next((
                        row for row in library if row["name"].casefold() == " ".join(name.split()).casefold()
                        and row["equipment"] == equipment
                    ), None)
                status = f'Библиотека · {mapped["name"]}' if mapped else "Будет создано при сохранении"
                count = len(entry["sets"]) if isinstance(entry.get("sets"), list) else 0
                lines.append(f'{name} · {EQUIPMENT.get(str(equipment), "—")} · {count} подх. · {status}')
        self.details.setPlainText("\n".join(lines))

    def _edit_workout(self) -> None:
        item = self._current()
        if item is None or self.preview.errors:
            return
        dialog = WorkoutDialog(self.repo, item, self, preview=True)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.result_workout is not None:
            rows = self.preview.document["workouts"]
            rows[next(index for index, row in enumerate(rows) if row is item)] = dialog.result_workout
            self.preview = validate_import(self.preview.document)
            self._refresh()

    def _edit_json(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Редактор исходных полей")
        dialog.resize(740, 590)
        layout = QVBoxLayout(dialog)
        initial = json.dumps(self.preview.document or {"schema_version": 1, "workouts": []},
                             indent=2, ensure_ascii=False)
        if not self.preview.document and self.path.suffix.casefold() == ".json":
            try:
                initial = self.path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError):
                pass
        raw = QPlainTextEdit(initial)
        raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(raw)
        controls = QHBoxLayout()
        controls.addStretch()
        controls.addWidget(button("Отмена", dialog.reject))

        def update() -> None:
            try:
                payload = json.loads(raw.toPlainText())
            except ValueError as exc:
                QMessageBox.warning(dialog, "Ошибка JSON", str(exc))
                return
            if payload == self.preview.document:
                dialog.accept()
                return
            self.preview = validate_import(portable_document(payload) if isinstance(payload, dict) else payload)
            dialog.accept()
            self._refresh()

        controls.addWidget(button("Проверить поля", update, primary=True))
        layout.addLayout(controls)
        dialog.exec()

    def _commit(self) -> None:
        preview = validate_import(self.preview.document)
        if preview.errors:
            self.preview = preview
            self._refresh()
            return
        duplicate_count = sum(workout_key(item) in self._duplicates() for item in preview.workouts)
        text = f"Сохранить тренировок: {len(preview.workouts)}?"
        if duplicate_count:
            text += f"\nВозможные дубликаты: {duplicate_count}. Они будут сохранены отдельными записями."
        if preview.warnings or self.source_warnings:
            text += "\nНеизвестные поля будут пропущены."
        if QMessageBox.question(
            self, "Подтверждение импорта", text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self.count = len(self.repo.import_workouts(preview.workouts, self.path.name))
        self.accept()


class ReportDialog(QDialog):
    REPORTS = (
        ("workout", "Отдельная тренировка"), ("exercise", "История упражнения"),
        ("week", "Тренировки за неделю"), ("month", "Тренировки за месяц"), ("range", "Тренировки за период"),
        ("compare", "Сравнение периодов"), ("history", "Полный отчёт о тренировках"),
        ("body", "Физическая трансформация"), ("combined", "Комплексный отчёт"),
    )
    FORMATS = {
        ".html": "HTML (*.html)", ".md": "Markdown (*.md)", ".json": "JSON (*.json)", ".csv": "CSV (*.csv)",
    }

    def __init__(self, repo, parent=None, *, activity_date: str | None = None):
        super().__init__(parent)
        self.repo = repo
        self.path = None
        self.setWindowTitle("Формирование отчёта")
        self.resize(680, 520)
        layout = QVBoxLayout(self)
        forms = QFormLayout()
        self.scope = QComboBox()
        for key, title in self.REPORTS:
            self.scope.addItem(title, key)
        self.scope.setCurrentIndex(self.scope.findData("combined"))
        self.format = QComboBox()
        for suffix, caption in self.FORMATS.items():
            self.format.addItem(caption, suffix)
        self.workout = QComboBox()
        for item in repo.list_workouts():
            self.workout.addItem(f'{datestr(item["date"])} · {item["name"]}', item["id"])
        self.exercise = QComboBox()
        for item in repo.list_exercises():
            self.exercise.addItem(f'{item["name"]} · {EQUIPMENT.get(item["equipment"], "—")}', item["id"])
        self.period = PeriodFields()
        self.calendar_day = date_edit()
        self.compare = self._comparison_form()
        complex_period = self._complex_period_form(activity_date)
        forms.addRow("Отчёт", self.scope)
        forms.addRow("Формат", self.format)
        self._rows = [
            (label("Тренировка"), self.workout), (label("Упражнение"), self.exercise),
            (label("Дата в выбранной неделе / месяце"), self.calendar_day),
            (label("Период"), self.period), (label("Периоды A и B"), self.compare),
            (label("Дневник за"), complex_period),
        ]
        for caption, widget in self._rows:
            forms.addRow(caption, widget)
        layout.addLayout(forms)

        self.photo_panel, photos_layout = card()
        photos_layout.addWidget(label("Фотографии", "section"))
        photos_layout.addWidget(label("Отметьте только те снимки, которые должны войти в файл.", "muted"))
        self.photos = QListWidget()
        self.photos.setMinimumHeight(124)
        photos_layout.addWidget(self.photos)
        layout.addWidget(self.photo_panel, 1)

        controls = QHBoxLayout()
        controls.addStretch()
        controls.addWidget(button("Отмена", self.reject))
        controls.addWidget(button("Сохранить отчёт…", lambda: error_dialog(self, self._export), primary=True))
        layout.addLayout(controls)
        self.scope.currentIndexChanged.connect(self._refresh)
        self.period.kind.currentIndexChanged.connect(self._refresh_photos)
        self.period.first.dateChanged.connect(self._refresh_photos)
        self.period.last.dateChanged.connect(self._refresh_photos)
        self.complex_scope.currentIndexChanged.connect(self._refresh_complex_period)
        for widget in (self.complex_day, self.complex_first, self.complex_last):
            widget.dateChanged.connect(self._refresh_photos)
        self._refresh_complex_period()
        self._refresh()

    def _complex_period_form(self, activity_date: str | None) -> QWidget:
        widget = QWidget()
        row = QHBoxLayout(widget)
        row.setContentsMargins(0, 0, 0, 0)
        self.complex_scope = QComboBox()
        for code, name in (
            ("all", "Вся история"), ("day", "День"), ("week", "Неделя"),
            ("month", "Месяц"), ("custom", "Произвольный период"),
        ):
            self.complex_scope.addItem(name, code)
        if activity_date:
            self.complex_scope.setCurrentIndex(self.complex_scope.findData("day"))
        self.complex_day = date_edit(activity_date)
        self.complex_day.setToolTip("Выберите дату внутри нужного периода.")
        self.complex_first = date_edit(date.today().replace(day=1))
        self.complex_last = date_edit()
        self.complex_dash = label("—", "muted")
        for field in (self.complex_scope, self.complex_day, self.complex_first, self.complex_dash, self.complex_last):
            row.addWidget(field)
        row.addStretch()
        return widget

    def _refresh_complex_period(self) -> None:
        scope = self.complex_scope.currentData()
        self.complex_day.setVisible(scope in ("day", "week", "month"))
        for widget in (self.complex_first, self.complex_dash, self.complex_last):
            widget.setVisible(scope == "custom")
        self._refresh_photos()

    @staticmethod
    def _calendar_bounds(code: str, selected: str) -> tuple[str, str]:
        anchor = date.fromisoformat(selected)
        if code == "week":
            start = anchor - timedelta(days=anchor.weekday())
            end = date.fromordinal(min(start.toordinal() + 6, date.max.toordinal()))
        elif code == "month":
            start = anchor.replace(day=1)
            end = anchor.replace(day=monthrange(anchor.year, anchor.month)[1])
        else:
            start = end = anchor
        return start.isoformat(), end.isoformat()

    def _complex_bounds(self) -> tuple[str | None, str | None]:
        scope = self.complex_scope.currentData()
        if scope == "all":
            return None, None
        if scope == "custom":
            first, last = date_value(self.complex_first), date_value(self.complex_last)
            if first > last:
                raise ValueError("Начало выбранного периода должно быть раньше окончания.")
            return first, last
        return self._calendar_bounds(scope, date_value(self.complex_day))

    def _comparison_form(self) -> QWidget:
        widget = QWidget()
        form = QFormLayout(widget)
        form.setContentsMargins(0, 0, 0, 0)
        today = date.today()
        month = today.replace(day=1)
        last_month = month - timedelta(days=1)
        self.compare_dates = (date_edit(last_month.replace(day=1)), date_edit(last_month), date_edit(month), date_edit(today))
        for name, first, last in (("A", *self.compare_dates[:2]), ("B", *self.compare_dates[2:])):
            row = QHBoxLayout()
            row.addWidget(first)
            row.addWidget(label("—", "muted"))
            row.addWidget(last)
            form.addRow(name, row)
        return widget

    def _refresh(self) -> None:
        kind = self.scope.currentData()
        visible = (
            kind == "workout", kind == "exercise", kind in ("week", "month"),
            kind in ("exercise", "range", "body"), kind == "compare", kind == "combined",
        )
        for (caption, widget), show in zip(self._rows, visible):
            caption.setVisible(show)
            widget.setVisible(show)
        self.photo_panel.setVisible(kind in ("body", "combined"))
        self._refresh_photos()

    def _refresh_photos(self) -> None:
        checked = {
            self.photos.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.photos.count())
            if self.photos.item(index).checkState() == Qt.CheckState.Checked
        }
        self.photos.clear()
        kind = self.scope.currentData()
        if kind not in ("body", "combined"):
            return
        try:
            first, last = self._complex_bounds() if kind == "combined" else self.period.bounds()
        except ValueError:
            return
        for row in self.repo.list_photos():
            if within(row["date"], first, last):
                item = QListWidgetItem(f'{datestr(row["date"])} · {PHOTO_ANGLES.get(row["angle"], row["angle"])} · {row["original_name"]}')
                item.setData(Qt.ItemDataRole.UserRole, row["id"])
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if row["id"] in checked else Qt.CheckState.Unchecked)
                self.photos.addItem(item)

    def _export(self) -> None:
        kind = self.scope.currentData()
        workouts = self.repo.list_workouts() if kind != "combined" else []
        measurements = []
        photos = []
        comparison = {}
        first, last = None, None
        if kind == "workout":
            if self.workout.currentData() is None:
                raise ValueError("Создайте тренировку для отчёта.")
            workouts = [item for item in workouts if item["id"] == self.workout.currentData()]
        if kind in ("exercise", "range", "body"):
            first, last = self.period.bounds()
        if kind == "combined":
            first, last = self._complex_bounds()
        if kind == "exercise":
            identity = self.exercise.currentData()
            if identity is None:
                raise ValueError("Добавьте упражнение в библиотеку.")
            workouts = [
                {**item, "exercises": [exercise for exercise in item["exercises"] if exercise["exercise_id"] == identity]}
                for item in workouts
            ]
            workouts = [item for item in workouts if item["exercises"]]
        if kind in ("week", "month"):
            first, last = self._calendar_bounds(kind, date_value(self.calendar_day))
        if kind == "body":
            measurements = [item for item in self.repo.list_measurements() if within(item["date"], first, last)]
        if kind in ("body", "combined"):
            checked = {
                self.photos.item(index).data(Qt.ItemDataRole.UserRole)
                for index in range(self.photos.count())
                if self.photos.item(index).checkState() == Qt.CheckState.Checked
            }
            photos = [
                ReportPhoto(self.repo.data_dir / "photos" / item["filename"], item["date"], item["angle"], item["caption"] or "")
                for item in self.repo.list_photos() if item["id"] in checked and within(item["date"], first, last)
            ]
        if kind == "body":
            workouts = []
        if kind == "compare":
            a, b, c, d = (date_value(widget) for widget in self.compare_dates)
            if a > b or c > d:
                raise ValueError("Проверьте границы обоих периодов.")
            comparison = {
                f"A · {datestr(a)}–{datestr(b)}": period_stats(select_workouts(workouts, a, b), a, b),
                f"B · {datestr(c)}–{datestr(d)}": period_stats(select_workouts(workouts, c, d), c, d),
            }
            workouts = [item for item in workouts if within(item["date"], a, b) or within(item["date"], c, d)]
        else:
            workouts = select_workouts(workouts, first, last)

        suffix = self.format.currentData()
        directory = Path(folder_start(self.repo.get_setting("reports_dir"), self.repo.data_dir))
        target, _ = QFileDialog.getSaveFileName(
            self, "Куда сохранить отчёт", str(directory / f"GymTracker-{kind}-{date.today().isoformat()}{suffix}"),
            self.FORMATS[suffix],
        )
        if target:
            path = Path(target)
            if path.suffix.casefold() != suffix:
                path = path.with_suffix(suffix)
            if path != Path(target) and path.exists():
                if QMessageBox.question(
                    self, "Заменить файл?", str(path),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
                ) != QMessageBox.StandardButton.Yes:
                    return
            title = self.scope.currentText()
            if kind == "exercise":
                title += " · " + self.exercise.currentText()
            elif kind == "workout":
                title += " · " + self.workout.currentText()
            if first and last:
                title += f" · {datestr(first)}" if first == last else f" · {datestr(first)}–{datestr(last)}"
            if kind == "combined":
                export_complex_report(path, self.repo, title=title, first=first, last=last, photos=photos)
            else:
                export_report(
                    path, title=title, workouts=workouts, measurements=measurements, photos=photos,
                    summary=period_stats(workouts, first, last), comparison=comparison,
                )
            self.path = path
            self.accept()


class ExchangePage(QWidget):
    def __init__(self, repo, on_change):
        super().__init__()
        self.repo = repo
        self.on_change = on_change
        layout = QVBoxLayout(self)
        layout.addWidget(label("Импорт и экспорт", "title"))
        first, import_layout = card()
        import_layout.addWidget(label("Импорт тренировок", "section"))
        text = label("JSON, CSV или структурированный TXT. Перед сохранением откроется предпросмотр.", "muted")
        text.setWordWrap(True)
        import_layout.addWidget(text)
        actions = QHBoxLayout()
        actions.addWidget(button("Выбрать файл…", lambda: error_dialog(self, self.open_import), primary=True))
        actions.addWidget(button("Сохранить шаблон JSON…", lambda: error_dialog(self, self.export_template)))
        actions.addStretch()
        import_layout.addLayout(actions)
        layout.addWidget(first)
        second, report_layout = card()
        report_layout.addWidget(label("Отчёты", "section"))
        report_layout.addWidget(label("HTML, Markdown, JSON и CSV.", "muted"))
        report_layout.addWidget(button("Сформировать отчёт…", self.open_report), 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(second)
        layout.addWidget(label("История импорта", "section"))
        self.history = table(("Дата и время", "Файл", "Тренировок"))
        layout.addWidget(self.history, 1)

    def refresh(self) -> None:
        fill_table(self.history, (
            (f'{datestr(row["date"][:10])} {row["date"][11:19]}', row["source"], row["workout_count"])
            for row in self.repo.list_imports()
        ))

    def open_import(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self, "Импорт тренировок", str(Path.home()), "Данные тренировок (*.json *.csv *.txt *.tsv)",
        )
        if not filename:
            return
        path = Path(filename)
        preview = read_import(path)
        if preview.document:
            preview.document = portable_document(preview.document)
        dialog = ImportDialog(self.repo, path, preview, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.on_change()
            QMessageBox.information(self, "Импорт завершён", f"Сохранено тренировок: {dialog.count}.")

    def open_report(self, *, activity_date: str | None = None) -> None:
        dialog = ReportDialog(self.repo, self, activity_date=activity_date)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            QMessageBox.information(self, "Отчёт сохранён", str(dialog.path))

    def export_template(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Шаблон импорта", str(Path.home() / "workout_example.json"),
                                              "JSON (*.json)")
        if path:
            destination = Path(path)
            write_import_template(destination if destination.suffix else destination.with_suffix(".json"))
