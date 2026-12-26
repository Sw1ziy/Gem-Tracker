from __future__ import annotations

import math
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import Image, ImageOps
from PySide6.QtCore import QDate, QLocale, QRectF, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .files import PHOTO_ANGLES, PhotoStore
from .ui_common import PALETTES, Chart, button, label, table

if TYPE_CHECKING:
    from .storage import Repository


def control_dates(today: date) -> set[str]:
    horizon = max(2027 * 12 + 11, today.year * 12 + today.month - 1 + 11)
    return {
        f"{year:04d}-{month + 1:02d}-01"
        for index in range(2027 * 12, min(horizon, 9999 * 12 + 11) + 1)
        for year, month in [divmod(index, 12)]
    }


def is_control_date(day: str) -> bool:
    return day >= "2027-01-01" and day.endswith("-01")

MEASURES = {
    "weight_kg": ("Вес", "кг", "фунт", 2.2046226218487757),
    "waist_cm": ("Талия", "см", "дюйм", 1 / 2.54),
    "chest_cm": ("Грудь", "см", "дюйм", 1 / 2.54),
    "biceps_cm": ("Бицепс", "см", "дюйм", 1 / 2.54),
    "hips_cm": ("Бёдра", "см", "дюйм", 1 / 2.54),
}
IMAGE_FILTER = "Фотографии (*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff)"
USER_ROLE = Qt.ItemDataRole.UserRole
FILE_ERRORS = (ValueError, sqlite3.Error, OSError, Image.DecompressionBombError)


def _date_edit(day: QDate | None = None) -> QDateEdit:
    field = QDateEdit(day or QDate.currentDate())
    field.setDisplayFormat("dd.MM.yyyy")
    field.setCalendarPopup(True)
    field.setLocale(QLocale(QLocale.Language.Russian, QLocale.Country.Russia))
    field.setDateRange(QDate(1, 1, 1), QDate(9999, 12, 31))
    return field


def _iso_day(day: QDate) -> str:
    return day.toPython().isoformat()


def _qday(day: str) -> QDate:
    return QDate.fromString(day, Qt.DateFormat.ISODate)


def _display_day(day: str) -> str:
    return _qday(day).toString("dd.MM.yyyy")


def _number(value: float | None) -> str:
    if value is None:
        return ""
    return f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def _set_combo(
    box: QComboBox,
    choices: Iterable[tuple[str, object]],
    preferred: object = None,
    fallback: int = 0,
) -> None:
    was_blocked = box.blockSignals(True)
    box.clear()
    for label, key in choices:
        box.addItem(label, key)
    found = box.findData(preferred)
    box.setCurrentIndex(found if found >= 0 else fallback)
    box.blockSignals(was_blocked)


class BodyPage(QWidget):
    def __init__(
        self,
        repository: Repository,
        data_dir: Path | None = None,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.repository = repository
        self.on_change = on_change
        self.measurements = MeasurementsPage(repository, self._changed)
        self.photos = PhotosPage(repository, PhotoStore(repository, data_dir), self._changed)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.measurements, "Замеры")
        self.tabs.addTab(self.photos, "Фото")
        layout = QVBoxLayout(self)
        layout.addWidget(label("Прогресс тела", "title"))
        layout.addWidget(self.tabs)
        self.refresh()

    def refresh(self) -> None:
        self.measurements.refresh()
        self.photos.refresh()

    def _changed(self) -> None:
        if self.on_change is not None:
            self.on_change()


class MeasurementsPage(QWidget):
    def __init__(self, repository: Repository, on_change: Callable[[], None]) -> None:
        super().__init__()
        self.repository = repository
        self.on_change = on_change
        self.records: dict[str, dict] = {}
        self.imperial = False
        self.saved_text: dict[str, str] = {}

        self.table = table([""] * (len(MEASURES) + 2))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.currentCellChanged.connect(self._select_record)

        self.day = _date_edit()
        self.day.dateChanged.connect(self._show_record)
        self.fields: dict[str, QLineEdit] = {}
        self.labels: dict[str, QLabel] = {}
        form = QGridLayout()
        form.addWidget(QLabel("Дата"), 0, 0)
        form.addWidget(self.day, 0, 1)
        for index, key in enumerate(MEASURES):
            field = QLineEdit()
            field_label = QLabel()
            field_label.setBuddy(field)
            self.fields[key] = field
            self.labels[key] = field_label
            row, column = divmod(index, 2)
            form.addWidget(field_label, row + 1, column * 2)
            form.addWidget(field, row + 1, column * 2 + 1)

        self.notes = QTextEdit()
        self.notes.setAcceptRichText(False)
        self.notes.setPlaceholderText("Заметки")
        self.notes.setMaximumHeight(76)
        form.addWidget(self.notes, 4, 0, 1, 4)
        save = button("Сохранить замеры", self._save, primary=True)
        self.delete = button("Удалить замеры", self._delete)
        today = button("Сегодня", lambda: self.day.setDate(QDate.currentDate()))
        buttons = QHBoxLayout()
        for action in (save, self.delete, today):
            buttons.addWidget(action)
        buttons.addStretch()

        history_pane = QWidget()
        history_layout = QVBoxLayout(history_pane)
        history_layout.setContentsMargins(0, 0, 4, 0)
        history_layout.addWidget(label("Даты и замеры", "section"))
        history_layout.addWidget(self.table, 1)
        history_layout.addLayout(form)
        history_layout.addLayout(buttons)

        self.metric_picker = QComboBox()
        for key, (measure, _, _, _) in MEASURES.items():
            self.metric_picker.addItem(measure, key)
        self.metric_picker.currentIndexChanged.connect(self._draw_chart)
        self.chart = Chart()
        chart_pane = QWidget()
        chart_layout = QVBoxLayout(chart_pane)
        chart_layout.setContentsMargins(4, 0, 0, 0)
        chart_layout.addWidget(self.metric_picker)
        chart_layout.addWidget(self.chart, 1)

        splitter = QSplitter()
        splitter.addWidget(history_pane)
        splitter.addWidget(chart_pane)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 4)
        splitter.setChildrenCollapsible(False)
        splitter.setSizes([515, 360])
        layout = QVBoxLayout(self)
        layout.addWidget(splitter)

    def refresh(self) -> None:
        self.records = {row["date"]: row for row in self.repository.list_measurements()}
        self.imperial = self.repository.get_setting("units", "metric") == "imperial"

        for key, label in self.labels.items():
            label.setText(f"{MEASURES[key][0]}, {self._unit(key)}")
        headers = ["Дата", "Статус"]
        headers.extend(f"{MEASURES[key][0]}, {self._unit(key)}" for key in MEASURES)
        self.table.setHorizontalHeaderLabels(headers)
        days = sorted(control_dates(date.today()) | self.records.keys(), reverse=True)
        self.table.blockSignals(True)
        self.table.setRowCount(len(days))
        for index, day in enumerate(days):
            record = self.records.get(day, {})
            date_item = QTableWidgetItem(_display_day(day))
            date_item.setData(USER_ROLE, day)
            self.table.setItem(index, 0, date_item)
            status = "Контрольная" if is_control_date(day) else ""
            self.table.setItem(index, 1, QTableWidgetItem(status))
            for column, key in enumerate(MEASURES, start=2):
                value = self._convert(key, record.get(key))
                item = QTableWidgetItem(_number(value) or "—")
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(index, column, item)
        self.table.blockSignals(False)
        self._show_record()
        self._draw_chart()

    def _unit(self, key: str) -> str:
        return MEASURES[key][2 if self.imperial else 1]

    def _convert(self, key: str, value: float | None) -> float | None:
        return value * MEASURES[key][3] if self.imperial and value is not None else value

    def _select_record(self, row: int, *_: int) -> None:
        item = self.table.item(row, 0)
        if item is not None:
            self.day.setDate(_qday(item.data(USER_ROLE)))

    def _show_record(self, *_: object) -> None:
        day = _iso_day(self.day.date())
        record = self.records.get(day, {})
        for key, field in self.fields.items():
            text = _number(self._convert(key, record.get(key)))
            self.saved_text[key] = text
            field.setText(text)
        self.notes.setPlainText(record.get("notes") or "")
        self.delete.setEnabled(day in self.records)
        self.table.blockSignals(True)
        self.table.setCurrentCell(-1, -1)
        self.table.clearSelection()
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).data(USER_ROLE) == day:
                self.table.selectRow(row)
                break
        self.table.blockSignals(False)

    def _save(self) -> None:
        day = _iso_day(self.day.date())
        previous = self.records.get(day, {})
        values = {}
        for key, field in self.fields.items():
            entered = field.text().strip()
            if entered == self.saved_text[key]:
                values[key] = previous.get(key)
                continue
            if not entered:
                values[key] = None
                continue
            try:
                value = float(entered.replace(",", "."))
                if not math.isfinite(value) or value <= 0:
                    raise ValueError
            except ValueError:
                QMessageBox.warning(self, "Проверьте замеры", f"{MEASURES[key][0]} — введите число больше нуля.")
                field.setFocus()
                return
            values[key] = value / MEASURES[key][3] if self.imperial else value
        notes = self.notes.toPlainText().strip()
        if not notes and all(value is None for value in values.values()):
            QMessageBox.information(self, "Замеры", "Добавьте хотя бы один замер или заметку.")
            return
        try:
            self.repository.save_measurement({"date": day, "notes": notes, **values})
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Не удалось сохранить замеры", str(error))
            return
        self.refresh()
        self.on_change()

    def _delete(self) -> None:
        day = _iso_day(self.day.date())
        reply = QMessageBox.question(
            self,
            "Удалить замеры",
            f"Удалить замеры за {_display_day(day)}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            self.repository.delete_measurement(day)
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Не удалось удалить замеры", str(error))
            return
        self.refresh()
        self.on_change()

    def _draw_chart(self, *_: int) -> None:
        key = self.metric_picker.currentData()
        days = sorted(self.records)
        self.chart.draw_series(
            self.repository.get_setting("theme", "dark"),
            "Динамика замеров",
            [(MEASURES[key][0], days, [self._convert(key, self.records[day].get(key)) for day in days])],
            ordinate=self._unit(key),
        )


@dataclass
class Preview:
    pixmap: QPixmap
    width: int
    height: int


def _load_preview(path: Path, bound: tuple[int, int]) -> Preview:
    with Image.open(path) as original:
        width, height = original.size
        if original.getexif().get(274) in (5, 6, 7, 8):
            width, height = height, width
        original.draft(None, bound)
        image = ImageOps.exif_transpose(original)
        image.thumbnail(bound, Image.Resampling.LANCZOS)
        rgba = image.convert("RGBA")
        qt_image = QImage(
            rgba.tobytes(),
            rgba.width,
            rgba.height,
            rgba.width * 4,
            QImage.Format.Format_RGBA8888,
        ).copy()
        return Preview(QPixmap.fromImage(qt_image), width, height)


def common_scale(dimensions: Iterable[tuple[int, int]], width: float, height: float) -> float:
    return min((min(width / w, height / h) for w, h in dimensions), default=1.0)


class PhotoPreview(QWidget):
    def __init__(self, columns: int = 1) -> None:
        super().__init__()
        self.columns = columns
        self.images: list[Preview | None] = [None] * columns
        self.theme = "dark"
        self.setMinimumHeight(190)

    def show_photos(self, images: list[Preview | None]) -> None:
        self.images = images
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        palette = PALETTES.get(self.theme, PALETTES["dark"])
        area = self.rect().adjusted(8, 8, -8, -8)
        width = max(0.0, area.width() / self.columns - 6)
        height = max(0, area.height())
        scale = common_scale(
            ((image.width, image.height) for image in self.images if image),
            width,
            height,
        )
        for index, image in enumerate(self.images):
            column = QRectF(area.x() + index * (width + 6) + 3, area.y(), width, height)
            painter.fillRect(column, QColor(palette["panel"]))
            if image is None:
                painter.setPen(QColor(palette["muted"]))
                painter.drawText(column, Qt.AlignmentFlag.AlignCenter, "Нет фотографии")
                continue
            draw_width, draw_height = image.width * scale, image.height * scale
            target = QRectF(
                column.center().x() - draw_width / 2,
                column.center().y() - draw_height / 2,
                draw_width,
                draw_height,
            )
            painter.drawPixmap(target, image.pixmap, QRectF(image.pixmap.rect()))
        painter.end()


class PhotosPage(QWidget):
    def __init__(
        self,
        repository: Repository,
        store: PhotoStore,
        on_change: Callable[[], None],
    ) -> None:
        super().__init__()
        self.repository = repository
        self.store = store
        self.on_change = on_change
        self.records: dict[int, dict] = {}
        self.gallery_day = QComboBox()
        self.gallery_day.setMinimumContentsLength(12)
        self.gallery_day.currentIndexChanged.connect(self._populate_gallery)
        self.gallery = QListWidget()
        self.gallery.setIconSize(QSize(96, 76))
        self.gallery.setMinimumWidth(225)
        self.gallery.currentItemChanged.connect(self._select_photo)
        self.gallery.itemDoubleClicked.connect(self._open_selected)
        self.gallery_preview = PhotoPreview()
        self.gallery_caption = QLabel()
        self.gallery_caption.setTextFormat(Qt.TextFormat.PlainText)
        self.gallery_caption.setWordWrap(True)
        self.open_photo = QPushButton("Открыть оригинал")
        self.open_photo.clicked.connect(self._open_selected)
        self.remove_photo = QPushButton("Удалить фото")
        self.remove_photo.clicked.connect(self._remove_selected)

        gallery_tab = QWidget()
        gallery_layout = QVBoxLayout(gallery_tab)
        gallery_tools = QHBoxLayout()
        gallery_tools.addWidget(QLabel("Дата"))
        gallery_tools.addWidget(self.gallery_day)
        gallery_tools.addStretch()
        gallery_tools.addWidget(button("Загрузить фото", self._add, primary=True))
        gallery_layout.addLayout(gallery_tools)
        preview_pane = QWidget()
        preview_layout = QVBoxLayout(preview_pane)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.addWidget(self.gallery_preview, 1)
        preview_layout.addWidget(self.gallery_caption)
        gallery_actions = QHBoxLayout()
        gallery_actions.addStretch()
        gallery_actions.addWidget(self.open_photo)
        gallery_actions.addWidget(self.remove_photo)
        preview_layout.addLayout(gallery_actions)
        splitter = QSplitter()
        splitter.addWidget(self.gallery)
        splitter.addWidget(preview_pane)
        splitter.setStretchFactor(1, 1)
        splitter.setChildrenCollapsible(False)
        gallery_layout.addWidget(splitter, 1)

        self.comparison_days = [QComboBox(), QComboBox()]
        self.comparison_photos = [QComboBox(), QComboBox()]
        self.angle = QComboBox()
        self.angle.addItem("Все ракурсы", None)
        for key, angle_name in PHOTO_ANGLES.items():
            self.angle.addItem(angle_name, key)
        for box in self.comparison_days:
            box.currentIndexChanged.connect(self._populate_comparison)
        self.angle.currentIndexChanged.connect(self._populate_comparison)
        for box in self.comparison_photos:
            box.currentIndexChanged.connect(self._draw_comparison)

        self.comparison = PhotoPreview(columns=2)
        comparison_tab = QWidget()
        compare_layout = QVBoxLayout(comparison_tab)
        controls = QHBoxLayout()
        controls.addWidget(QLabel("Ракурс"))
        controls.addWidget(self.angle)
        controls.addStretch()
        compare_layout.addLayout(controls)
        columns = QGridLayout()
        for index, (day, photo) in enumerate(zip(self.comparison_days, self.comparison_photos)):
            date_label = QLabel("Первая дата" if index == 0 else "Вторая дата")
            date_label.setBuddy(day)
            columns.addWidget(date_label, 0, index)
            columns.addWidget(day, 1, index)
            photo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            photo.setMinimumContentsLength(14)
            columns.addWidget(photo, 2, index)
            columns.setColumnStretch(index, 1)
        compare_layout.addLayout(columns)
        compare_layout.addWidget(self.comparison, 1)

        tabs = QTabWidget()
        tabs.addTab(gallery_tab, "Галерея")
        tabs.addTab(comparison_tab, "Сравнение")
        layout = QVBoxLayout(self)
        layout.addWidget(tabs)

    def refresh(self, gallery_day: str | None = None, selected: int | None = None) -> None:
        theme = self.repository.get_setting("theme", "dark")
        self.gallery_preview.theme = self.comparison.theme = theme
        previous_days = {photo["date"] for photo in self.records.values()}
        self.records = {photo["id"]: photo for photo in self.repository.list_photos()}
        days = sorted({photo["date"] for photo in self.records.values()}, reverse=True)
        choices = [(_display_day(day), day) for day in days]
        _set_combo(self.gallery_day, choices, gallery_day or self.gallery_day.currentData())
        for index, box in enumerate(self.comparison_days):
            fallback = len(choices) - 1 if index == 0 else 0
            preferred = box.currentData() if len(previous_days) > 1 else None
            _set_combo(box, choices, preferred, fallback)
        self._populate_gallery(selected=selected)
        self._populate_comparison()

    def _populate_gallery(self, *_: object, selected: int | None = None) -> None:
        current = self.gallery.currentItem()
        old_id = selected if selected is not None else (current.data(USER_ROLE) if current else None)
        self.gallery.blockSignals(True)
        self.gallery.clear()
        day = self.gallery_day.currentData()
        selected_row = 0
        for photo_id, photo in self.records.items():
            if photo["date"] != day:
                continue
            if photo_id == old_id:
                selected_row = self.gallery.count()
            angle = PHOTO_ANGLES.get(photo["angle"], photo["angle"])
            item = QListWidgetItem(f"{angle}\n{photo['original_name']}")
            item.setData(USER_ROLE, photo_id)
            thumb = self._preview(photo, (96, 76))
            if thumb is not None:
                item.setIcon(QIcon(thumb.pixmap))
            self.gallery.addItem(item)
        self.gallery.setCurrentRow(selected_row)
        self.gallery.blockSignals(False)
        self._select_photo()

    def _photo(self) -> dict | None:
        item = self.gallery.currentItem()
        return self.records.get(item.data(USER_ROLE)) if item is not None else None

    def _select_photo(self, *_: object) -> None:
        photo = self._photo()
        preview = self._preview(photo)
        self.gallery_preview.show_photos([preview])
        self.open_photo.setEnabled(preview is not None)
        self.remove_photo.setEnabled(photo is not None)
        self.gallery_caption.setText(
            "Загрузите фотографию, чтобы начать." if photo is None else
            photo["original_name"] + (f"  ·  {photo['caption']}" if photo.get("caption") else "")
        )

    def _populate_comparison(self, *_: object) -> None:
        angle = self.angle.currentData()
        for day, box in zip(self.comparison_days, self.comparison_photos):
            choices = [
                (f"{PHOTO_ANGLES.get(photo['angle'], photo['angle'])} · {photo['original_name']}", photo_id)
                for photo_id, photo in self.records.items()
                if photo["date"] == day.currentData() and (angle is None or angle == photo["angle"])
            ]
            _set_combo(box, choices, box.currentData())
        self._draw_comparison()

    def _draw_comparison(self, *_: object) -> None:
        self.comparison.show_photos([
            self._preview(self.records.get(box.currentData())) for box in self.comparison_photos
        ])

    def _preview(
        self, photo: dict | None, bound: tuple[int, int] = (1800, 1800),
    ) -> Preview | None:
        if photo is None:
            return None
        try:
            return _load_preview(self.store.path(photo["filename"]), bound)
        except FILE_ERRORS:
            return None

    def _open_selected(self, *_: object) -> None:
        photo = self._photo()
        if photo is None:
            return
        try:
            path = self.store.path(photo["filename"])
            if not path.is_file() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve()))):
                raise OSError("Файл отсутствует или система не смогла его открыть.")
        except FILE_ERRORS as error:
            QMessageBox.warning(self, "Не удалось открыть оригинал", str(error))

    def _remove_selected(self) -> None:
        photo = self._photo()
        if photo is None:
            return
        reply = QMessageBox.question(
            self,
            "Удалить фотографию",
            f"Удалить снимок {photo['original_name']} из дневника?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.delete(photo)
        except FILE_ERRORS as error:
            QMessageBox.warning(self, "Не удалось удалить фотографию", str(error))
        self.refresh()
        self.on_change()

    def _add(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Загрузить фото")
        date_value = self.gallery_day.currentData()
        day = _date_edit(_qday(date_value) if date_value else None)
        angle = QComboBox()
        for key, label in PHOTO_ANGLES.items():
            angle.addItem(label, key)
        caption = QLineEdit()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Выбрать файлы…")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form = QFormLayout(dialog)
        form.addRow("Дата", day)
        form.addRow("Ракурс", angle)
        form.addRow("Подпись", caption)
        form.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        sources, _ = QFileDialog.getOpenFileNames(self, "Выберите фотографии", "", IMAGE_FILTER)
        day_value = _iso_day(day.date())
        selected = None
        failures = []
        for source in sources:
            path = Path(source)
            try:
                selected = self.store.add(path, day_value, angle.currentData(), caption.text())
            except FILE_ERRORS as error:
                failures.append(f"{path.name}: {error}")
        if selected is not None:
            self.refresh(day_value, selected)
            self.on_change()
        if failures:
            QMessageBox.warning(self, "Некоторые фото не загружены", "\n".join(failures))
