from __future__ import annotations

import os

import pytest
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox

from gym_tracker.exchange import ASSETS, read_import
from gym_tracker.storage import Repository
from gym_tracker.ui_exchange import ImportDialog, ReportDialog, portable_document
from gym_tracker.ui_main import MainWindow


@pytest.fixture()
def repo(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(["test-gym-tracker"])
    repository = Repository(tmp_path)
    yield app, repository
    repository.close()


def test_import_commit_and_duplicate_confirmation(repo, monkeypatch):
    _, repository = repo
    path = ASSETS / "workout_example.json"
    preview = read_import(path)
    preview.document = portable_document(preview.document)
    dialog = ImportDialog(repository, path, preview)
    assert repository.list_workouts() == []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    dialog._commit()
    assert repository.list_workouts() == []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    dialog._commit()
    assert dialog.result() == QDialog.DialogCode.Accepted
    duplicate = ImportDialog(repository, path, preview)
    assert duplicate.rows.item(0, 3).text() == "Возможный дубликат"
    duplicate._commit()
    assert len(repository.list_workouts()) == 2


def test_preview_opens_for_invalid_structure_and_retains_csv_warnings(repo, tmp_path):
    _, repository = repo
    bad = tmp_path / "bad.json"
    bad.write_text(
        '{"schema_version":1,"workouts":[{"date":"2027-01-05","name":"Demo",'
        '"exercises":[{"name":"Bench","equipment":[],"sets":[]}]}]}',
        encoding="utf-8",
    )
    dialog = ImportDialog(repository, bad, read_import(bad))
    assert not dialog.commit.isEnabled()
    assert "equipment" in dialog.details.toPlainText()
    sample = tmp_path / "sample.csv"
    sample.write_text("date,workout_name,exercise_name,unknown_column\n2027-01-05,Demo,Bench,abc\n",
                      encoding="utf-8")
    dialog = ImportDialog(repository, sample, read_import(sample))
    assert "unknown_column" in dialog.details.toPlainText()
    assert "abc" in dialog.details.toPlainText()


def test_navigate_calendar_statistics_and_export_html(repo, tmp_path, monkeypatch):
    app, repository = repo
    repository.import_workouts(read_import(ASSETS / "workout_example.json").workouts, "example")
    repository.save_measurement({"date": "2027-01-05", "weight_kg": 76.5})
    window = MainWindow(repository)
    window.show()
    try:
        for index in range(len(window.pages)):
            window.navigate(index)
            app.processEvents()
        assert window.workouts.table.rowCount() == 1
        assert window.statistics.history.rowCount() == 1
        window.calendar.calendar.setSelectedDate(QDate(2027, 1, 5))
        assert window.calendar.sessions.rowCount() == 1

        dialog = ReportDialog(repository)
        target = tmp_path / "result.html"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(target), "HTML"))
        dialog._export()
        assert dialog.result() == QDialog.DialogCode.Accepted
        contents = target.read_text(encoding="utf-8")
        assert "Жим штанги лёжа" in contents
        assert "76.5" in contents
        assert "data:image/png;base64," in contents
    finally:
        window.close()
