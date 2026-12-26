from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import date, timedelta
from pathlib import Path
from sqlite3 import Error as DatabaseError

import matplotlib.dates as mdates
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from matplotlib.ticker import FixedLocator, MaxNLocator
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDateEdit, QFrame, QHeaderView, QLabel,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .analytics import PERIODS, period_bounds


PALETTES = {
    "dark": dict(bg="#10141d", panel="#181e2a", rail="#141925", field="#202838", line="#323d50",
                 text="#eef3fc", muted="#a6b3ca", accent="#73e0b0", pressed="#96efc7"),
    "light": dict(bg="#f0f4f8", panel="#ffffff", rail="#e5edf5", field="#f0f4f8", line="#c8d4e3",
                  text="#182638", muted="#4c617a", accent="#54c494", pressed="#77d6af"),
}


def stylesheet(theme: str) -> str:
    p = PALETTES.get(theme, PALETTES["dark"])
    return """
    QWidget { color: %(text)s; font-family: "Segoe UI"; font-size: 13px; }
    QMainWindow, QDialog, QMessageBox, QMenu { background: %(bg)s; }
    QFrame[role="rail"] { background: %(rail)s; border-right: 1px solid %(line)s; }
    QFrame[role="card"] { background: %(panel)s; border: 1px solid %(line)s; border-radius: 12px; }
    QLabel[role="title"] { font-size: 27px; font-weight: 700; }
    QLabel[role="headline"] { font-size: 22px; font-weight: 650; }
    QLabel[role="section"] { font-size: 16px; font-weight: 650; }
    QLabel[role="muted"] { color: %(muted)s; }
    QPushButton, QToolButton {
        background: %(field)s; border: 1px solid %(line)s; border-radius: 7px; padding: 7px 12px;
    }
    QPushButton:hover, QToolButton:hover { border-color: %(accent)s; }
    QPushButton:focus, QToolButton:focus { border: 1px solid %(accent)s; }
    QPushButton[role="primary"] { background: %(accent)s; color: #12281f; border-color: %(accent)s; font-weight: 650; }
    QPushButton[role="primary"]:hover { background: %(pressed)s; }
    QPushButton:disabled { color: %(muted)s; }
    QPushButton[role="nav"] { text-align: left; background: transparent; border: 1px solid transparent; padding: 9px 10px; }
    QPushButton[role="nav"]:hover, QPushButton[role="nav"]:focus { background: %(field)s; border-color: %(line)s; }
    QPushButton[role="nav"]:checked { background: %(field)s; border-left: 3px solid %(accent)s; font-weight: 650; }
    QLineEdit, QDateEdit, QTimeEdit, QSpinBox, QDoubleSpinBox, QComboBox,
    QPlainTextEdit, QTextEdit, QListWidget, QTableWidget {
        background: %(panel)s; border: 1px solid %(line)s; border-radius: 5px;
        selection-background-color: %(accent)s; selection-color: #12281f;
    }
    QLineEdit, QSpinBox, QDoubleSpinBox, QDateEdit, QTimeEdit, QComboBox { padding: 4px 7px; min-height: 19px; }
    QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus { border: 1px solid %(accent)s; }
    QComboBox QAbstractItemView { background: %(panel)s; border: 1px solid %(line)s; }
    QHeaderView::section { background: %(field)s; padding: 6px; border: 0; border-right: 1px solid %(line)s; }
    QTableWidget { gridline-color: %(line)s; alternate-background-color: %(field)s; }
    QTabWidget::pane { border: 1px solid %(line)s; border-radius: 7px; }
    QTabBar::tab { background: %(field)s; padding: 8px 14px; border-bottom: 2px solid %(line)s; }
    QTabBar::tab:selected { border-bottom-color: %(accent)s; }
    QCalendarWidget QWidget { background: %(panel)s; }
    QCalendarWidget QToolButton { background: %(field)s; padding: 2px 6px; }
    QCalendarWidget QAbstractItemView { selection-background-color: %(accent)s; selection-color: #12281f; }
    QScrollArea { border: 0; background: transparent; }
    QSplitter::handle { background: %(line)s; }
    """ % p


def label(value: str, role: str | None = None) -> QLabel:
    widget = QLabel(value)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        widget.setProperty("role", role)
    return widget


def button(value: str, action: Callable, *, primary: bool = False) -> QPushButton:
    widget = QPushButton(value)
    if primary:
        widget.setProperty("role", "primary")
    widget.clicked.connect(action)
    return widget


def card() -> tuple[QFrame, QVBoxLayout]:
    panel = QFrame()
    panel.setProperty("role", "card")
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(15, 13, 15, 13)
    return panel, layout


def table(headings: Sequence[str]) -> QTableWidget:
    widget = QTableWidget(0, len(headings))
    widget.setHorizontalHeaderLabels(list(headings))
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setAlternatingRowColors(True)
    widget.verticalHeader().hide()
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    return widget


def fill_table(widget: QTableWidget, rows: Iterable[tuple], ids: Iterable[int] | None = None) -> None:
    materialized = list(rows)
    row_ids = list(ids) if ids is not None else []
    widget.setRowCount(len(materialized))
    for row, values in enumerate(materialized):
        for column, value in enumerate(values):
            item = QTableWidgetItem(str(value))
            if column == 0 and row < len(row_ids):
                item.setData(Qt.ItemDataRole.UserRole, row_ids[row])
            widget.setItem(row, column, item)
    if materialized:
        widget.selectRow(0)


def selected_id(widget: QTableWidget) -> int | None:
    item = widget.item(widget.currentRow(), 0)
    return item.data(Qt.ItemDataRole.UserRole) if item else None


def number(value: float | int | None, *, partial: bool = False, precision: int = 1) -> str:
    if value is None:
        return "—"
    text = f"{value:,.{precision}f}"
    if precision:
        text = text.rstrip("0").rstrip(".")
    return text.replace(",", "\u202f").replace(".", ",") + (" *" if partial else "")


def datestr(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d.%m.%Y")


def date_edit(value: date | str | None = None) -> QDateEdit:
    widget = QDateEdit()
    widget.setCalendarPopup(True)
    widget.setDisplayFormat("dd.MM.yyyy")
    widget.setDateRange(QDate(1900, 1, 1), QDate(9999, 12, 31))
    if isinstance(value, str):
        value = date.fromisoformat(value)
    widget.setDate(QDate(value.year, value.month, value.day) if value else QDate.currentDate())
    return widget


def date_value(widget: QDateEdit) -> str:
    return widget.date().toString(Qt.DateFormat.ISODate)


def error_dialog(parent: QWidget, action: Callable, title: str = "Операция не выполнена"):
    try:
        return action()
    except (OSError, ValueError, DatabaseError) as exc:
        QMessageBox.warning(parent, title, str(exc))


def folder_start(value: object, default: Path | None = None) -> str:
    folder = Path(value) if isinstance(value, str) and value else default
    return str(folder) if folder and folder.is_dir() else str(Path.home())


class PeriodFields(QWidget):
    def __init__(self, *, selection: str = "all"):
        super().__init__()
        from PySide6.QtWidgets import QHBoxLayout

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.kind = QComboBox()
        for code, text in PERIODS.items():
            self.kind.addItem(text, code)
        self.first = date_edit(period_bounds("month")[0])
        self.last = date_edit()
        self.from_label, self.to_label = label("с"), label("по")
        layout.addWidget(self.kind)
        for widget in (self.from_label, self.first, self.to_label, self.last):
            layout.addWidget(widget)
        layout.addStretch()
        self.kind.currentIndexChanged.connect(self._visibility)
        self.kind.setCurrentIndex(self.kind.findData(selection))
        self._visibility()

    def _visibility(self) -> None:
        custom = self.kind.currentData() == "custom"
        for widget in (self.from_label, self.first, self.to_label, self.last):
            widget.setVisible(custom)

    def bounds(self) -> tuple[str | None, str | None]:
        if self.kind.currentData() != "custom":
            return period_bounds(self.kind.currentData())
        first, last = date_value(self.first), date_value(self.last)
        if first > last:
            raise ValueError("Начало периода должно быть раньше окончания.")
        return first, last


class Chart(FigureCanvasQTAgg):
    def __init__(self):
        self.figure = Figure(figsize=(7, 2.45))
        self.figure.subplots_adjust(left=0.13, right=0.96, top=0.85, bottom=0.18)
        super().__init__(self.figure)
        self.setMinimumHeight(190)

    def draw_series(
        self, theme: str, title: str, cases: Iterable[tuple[str, Sequence[str], Sequence[float | None]]],
        *, ordinate: str = "", bars: bool = False,
    ) -> None:
        p = PALETTES.get(theme, PALETTES["dark"])
        self.figure.clear()
        self.figure.set_facecolor(p["panel"])
        axis = self.figure.add_subplot()
        axis.set_facecolor(p["panel"])
        axis.set_title(title, loc="left", color=p["text"], fontsize=11, pad=9)
        axis.set_ylabel(ordinate, color=p["muted"], fontsize=9)
        axis.tick_params(colors=p["muted"], labelsize=8, length=0)
        for spine in axis.spines.values():
            spine.set_visible(False)
        colors = (p["accent"], "#84a9ee", "#d596e8", "#e7ae6a")
        drawn = 0
        days = set()
        bar_peak = 0
        for index, (name, keys, values) in enumerate(cases):
            if not any(value is not None for value in values):
                continue
            x = [date.fromisoformat(key) for key in keys]
            days.update(x)
            y = [float("nan") if value is None else value for value in values]
            color = colors[index % len(colors)]
            if bars:
                axis.bar(x, y, color=color, label=name, width=0.7)
                bar_peak = max(bar_peak, max(value for value in values if value is not None))
            else:
                axis.plot(x, y, label=name, color=color, linewidth=1.8, marker="o", markersize=4)
            drawn += 1
        if drawn:
            first, last = min(days), max(days)
            if first == last:
                axis.set_xlim(first - timedelta(days=2), last + timedelta(days=2))
                locator = FixedLocator([mdates.date2num(first)])
            elif (last - first).days < 7:
                locator = mdates.DayLocator()
            else:
                locator = mdates.AutoDateLocator(minticks=2, maxticks=7)
            axis.xaxis.set_major_locator(locator)
            if bars:
                axis.set_ylim(0, max(1, bar_peak * 1.12))
                axis.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=5))
            axis.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m.%y"))
            axis.grid(axis="y", alpha=0.26, color=p["muted"])
            axis.set_axisbelow(True)
            if drawn > 1:
                axis.legend(labelcolor=p["muted"], frameon=False, loc="upper left", fontsize=8)
        else:
            axis.set_xticks([])
            axis.set_yticks([])
            axis.text(0.5, 0.48, "Нет данных для графика", ha="center", color=p["muted"], transform=axis.transAxes)
        self.draw_idle()
