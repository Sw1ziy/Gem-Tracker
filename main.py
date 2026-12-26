from __future__ import annotations

import argparse
import os
import sys
import traceback
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QLibraryInfo, QLocale, QLockFile, QTimer, QTranslator
from PySide6.QtWidgets import QApplication, QMessageBox

from gym_tracker.storage import Repository
from gym_tracker.ui_main import MainWindow


def main() -> int:
    parser = argparse.ArgumentParser(description="Gym Tracker")
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--smoke-test", action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args()
    default_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "GymTracker"
    app = QApplication([sys.argv[0]])
    app.setApplicationName("Gym Tracker")
    app.setOrganizationName("Gym Tracker")
    app.setStyle("Fusion")
    locale = QLocale(QLocale.Language.Russian, QLocale.Country.Russia)
    QLocale.setDefault(locale)
    translator = QTranslator(app)
    translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    if translator.load(locale, "qtbase", "_", translations):
        app.installTranslator(translator)

    temp = TemporaryDirectory(prefix="gymtracker-smoke-") if options.smoke_test and not options.data_dir else None
    data_dir = (options.data_dir or (Path(temp.name) if temp else default_dir)).resolve()
    repo = None
    lock = None
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(data_dir / "application.lock"))
        if not lock.tryLock(0):
            if not options.smoke_test:
                QMessageBox.information(None, "Gym Tracker", "Этот профиль уже открыт в другом окне.")
            return 2
        repo = Repository(data_dir)
        window = MainWindow(repo)
        window.show()
        if options.smoke_test:
            from gym_tracker.activity_import import read_activity_import
            from gym_tracker.complex_reports import export_complex_report
            from gym_tracker.exchange import ASSETS, export_report, read_import

            demo = read_import(ASSETS / "workout_example.json")
            cycling = read_activity_import(ASSETS / "cycling_example.json")
            if demo.errors or cycling.errors:
                raise ValueError("\n".join(demo.errors + cycling.errors))
            with TemporaryDirectory(prefix="gymtracker-report-") as workdir:
                report = Path(workdir) / "smoke.html"
                export_report(report, title="Проверка сборки", workouts=demo.workouts)
                if "<html" not in report.read_text(encoding="utf-8"):
                    raise ValueError("Шаблон отчёта не загрузился.")
                combined = Path(workdir) / "day.html"
                day = cycling.activities[0]["date"]
                export_complex_report(combined, repo, title="Проверка дневного отчёта", first=day, last=day)
                if "<html" not in combined.read_text(encoding="utf-8"):
                    raise ValueError("Шаблон комплексного отчёта не загрузился.")
            for index in range(len(window.pages)):
                window.navigate(index)
                app.processEvents()
            QTimer.singleShot(100, app.quit)
        return app.exec()
    except Exception as exc:
        try:
            (data_dir / "startup-error.log").write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        if not options.smoke_test:
            QMessageBox.critical(None, "Ошибка запуска Gym Tracker", str(exc))
        return 1
    finally:
        if repo is not None:
            repo.close()
        if lock is not None:
            lock.unlock()
        if temp is not None:
            temp.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
