from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QFrame, QHBoxLayout, QMainWindow, QMessageBox,
    QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from .storage import Repository
from .ui_activity import ActivityPage
from .ui_body import BodyPage
from .ui_common import button, error_dialog, label, stylesheet
from .ui_exchange import ExchangePage
from .ui_pages import CalendarPage, Dashboard, SettingsPage, StatisticsPage
from .ui_workouts import ExercisesPage, WorkoutDialog, WorkoutsPage


PAGE_NAMES = (
    "Главная", "Календарь", "Активность", "Тренировки", "Упражнения", "Статистика",
    "Прогресс тела", "Импорт / экспорт", "Настройки",
)


class MainWindow(QMainWindow):
    def __init__(self, repo: Repository):
        super().__init__()
        self.repo = repo
        self.setWindowTitle("Gym Tracker")
        icon = QIcon(str(Path(__file__).with_name("assets") / "gym_tracker.ico"))
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.setMinimumSize(870, 650)
        self.resize(1240, 800)
        window_size = self.screen().availableGeometry()
        self.resize(min(self.width(), window_size.width()), min(self.height(), window_size.height()))
        root = QWidget()
        row = QHBoxLayout(root)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.setCentralWidget(root)

        rail = QFrame()
        rail.setProperty("role", "rail")
        rail.setFixedWidth(182)
        menu = QVBoxLayout(rail)
        menu.setContentsMargins(12, 17, 12, 14)
        menu.setSpacing(4)
        title = label("Gym Tracker", "headline")
        title.setContentsMargins(8, 3, 0, 14)
        menu.addWidget(title)

        self.nav = QButtonGroup(self)
        self.nav.setExclusive(True)
        self.stack = QStackedWidget()
        self.stack.setContentsMargins(12, 8, 12, 10)
        self.workouts = WorkoutsPage(repo)
        self.exercises = ExercisesPage(repo)
        self.exchange = ExchangePage(repo, self.refresh)
        self.calendar = CalendarPage(
            repo, open_workout=self.view_workout, create_workout=self.new_workout,
            copy_workout=lambda identity: self.workouts.open_editor(identity, copy=True),
            delete_workout=self.delete_workout, open_day=self.open_activity_day,
        )
        self.dashboard = Dashboard(
            repo, create=self.new_workout, import_file=self.open_import,
            open_workout=self.view_workout, report=self.exchange.open_report,
        )
        self.activity = ActivityPage(
            repo, on_change=self.refresh, open_workout=self.view_workout,
            create_workout=self.new_workout, open_report=self.exchange.open_report,
        )
        self.statistics = StatisticsPage(repo)
        self.body = BodyPage(repo, repo.data_dir, self.refresh_from_body)
        self.settings = SettingsPage(repo, self.refresh)
        self.pages = (
            self.dashboard, self.calendar, self.activity, self.workouts, self.exercises, self.statistics,
            self.body, self.exchange, self.settings,
        )

        self.shortcuts = []
        for index, (caption, page) in enumerate(zip(PAGE_NAMES, self.pages)):
            nav_button = QPushButton(caption)
            nav_button.setCheckable(True)
            nav_button.setProperty("role", "nav")
            nav_button.setToolTip(f"{caption} · Alt+{index + 1}")
            self.nav.addButton(nav_button, index)
            menu.addWidget(nav_button)
            self.stack.addWidget(page)
            self._shortcut(f"Alt+{index + 1}", lambda index=index: self.navigate(index))
        menu.addStretch()
        row.addWidget(rail)
        row.addWidget(self.stack, 1)
        self.nav.idClicked.connect(self.navigate)
        self.workouts.changed.connect(self.refresh)
        self.exercises.changed.connect(self.refresh)
        self._shortcut("Ctrl+N", self.new_workout)
        self._shortcut("Ctrl+I", self.open_import)
        self._shortcut("Ctrl+Shift+E", self.exchange.open_report)
        self._theme = None
        self.refresh()
        self.navigate(0)

    def _shortcut(self, key: str, action) -> None:
        shortcut = QShortcut(QKeySequence(key), self)
        shortcut.activated.connect(action)
        self.shortcuts.append(shortcut)

    def navigate(self, page: int) -> None:
        self.stack.setCurrentIndex(page)
        self.nav.button(page).setChecked(True)
        self.pages[page].refresh()

    def refresh(self) -> None:
        theme = self.repo.get_setting("theme", "dark")
        if theme != self._theme:
            QApplication.instance().setStyleSheet(stylesheet(theme))
            self._theme = theme
        for page in self.pages:
            page.refresh()

    def refresh_from_body(self) -> None:
        self.dashboard.refresh()
        self.activity.refresh()

    def new_workout(self, day: str | bool | None = None) -> None:
        if self.workouts.open_editor(date=day if isinstance(day, str) else None):
            self.navigate(self.pages.index(self.workouts))

    def view_workout(self, identity: int) -> None:
        workout = self.repo.get_workout(identity)
        if workout is None:
            return
        dialog = WorkoutDialog(self.repo, workout, self, read_only=True)
        edit = button("Редактировать…", lambda: dialog.done(20))
        actions = QHBoxLayout()
        actions.addWidget(edit)
        actions.addWidget(button("Оценка расхода…", lambda: dialog.done(21)))
        actions.addStretch()
        dialog.layout().insertLayout(dialog.layout().count() - 1, actions)
        result = dialog.exec()
        if result == 21:
            self.activity.edit_strength_estimate(workout)
        if result == 20:
            self.workouts.open_editor(identity)

    def delete_workout(self, identity: int) -> None:
        workout = self.repo.get_workout(identity)
        if workout is None:
            return
        if QMessageBox.question(
            self, "Удалить тренировку?", f'{workout["date"]} · {workout["name"]}',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            error_dialog(self, lambda: self.repo.delete_workout(identity))
            self.refresh()

    def open_activity_day(self, day: str) -> None:
        self.navigate(self.pages.index(self.activity))
        self.activity.set_day(day)

    def open_import(self) -> None:
        self.navigate(self.pages.index(self.exchange))
        error_dialog(self, self.exchange.open_import)
