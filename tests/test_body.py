from __future__ import annotations

import math
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

import pytest
from PIL import Image

from gym_tracker.files import PhotoStore, create_backup, restore_backup
from gym_tracker.storage import Repository


@pytest.fixture
def repo(tmp_path: Path):
    repository = Repository(tmp_path / "profile")
    try:
        yield repository
    finally:
        repository.close()


def make_image(path: Path, size: tuple[int, int] = (120, 80)) -> bytes:
    Image.new("RGB", size, "#8073e6").save(path)
    return path.read_bytes()


def test_photo_store_preserves_pixels_and_original_bytes(repo: Repository, tmp_path: Path) -> None:
    store = PhotoStore(repo)
    source = tmp_path / "Фото.png"
    original = make_image(source)
    identifier = store.add(source, "2027-01-01", "front", " Контрольный снимок ")
    [photo] = repo.list_photos()
    assert photo["id"] == identifier
    assert photo["original_name"] == source.name
    assert photo["caption"] == "Контрольный снимок"
    stored = store.path(photo["filename"])
    assert stored.read_bytes() == original

    invalid = tmp_path / "broken.jpg"
    invalid.write_bytes(b"not an image")
    with pytest.raises(ValueError, match="изображение"):
        store.add(invalid, "2027-01-01", "side")
    assert len(repo.list_photos()) == 1
    assert list(store.root.iterdir()) == [stored]

    store.delete(photo)
    assert source.read_bytes() == original
    assert repo.list_photos() == []
    assert not stored.exists()


def test_backup_restores_db_and_originals_across_restart(repo: Repository, tmp_path: Path) -> None:
    source = tmp_path / "side.jpg"
    original = make_image(source)
    store = PhotoStore(repo)
    photo_id = store.add(source, "2027-02-01", "side")
    repo.save_measurement({"date": "2027-02-01", "weight_kg": 83.75, "waist_cm": 80})
    repo.set_setting("units", "imperial")
    archive = tmp_path / "backup.zip"
    create_backup(repo, repo.data_dir, archive)

    store.delete(repo.list_photos()[0])
    store.add(source, "2027-03-01", "back")
    repo.delete_measurement("2027-02-01")
    repo.set_setting("units", "metric")
    restore_backup(repo, repo.data_dir, archive)
    assert repo.get_setting("units") == "imperial"
    assert repo.list_measurements()[0]["weight_kg"] == 83.75
    assert repo.connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1

    with closing(Repository(repo.data_dir)) as reopened:
        [photo] = reopened.list_photos()
        assert photo["id"] == photo_id
        assert photo["date"] == "2027-02-01"
        assert photo["angle"] == "side"
        assert photo["original_name"] == "side.jpg"
        assert store.path(photo["filename"]).read_bytes() == original
        assert len(list(store.root.iterdir())) == 1


def test_rejected_backup_keeps_live_profile(repo: Repository, tmp_path: Path) -> None:
    store = PhotoStore(repo)
    source = tmp_path / "photo.png"
    original = make_image(source)
    store.add(source, "2027-01-01", "front")
    store.add(source, "2027-02-01", "back")
    archive = tmp_path / "backup.zip"
    create_backup(repo, repo.data_dir, archive)
    broken = tmp_path / "broken.zip"
    with ZipFile(archive) as legitimate, ZipFile(broken, "w") as edited:
        second_photo = [name for name in legitimate.namelist() if name.endswith(".png")][1]
        for name in legitimate.namelist():
            edited.writestr(name, b"not an image" if name == second_photo else legitimate.read(name))

    repo.save_measurement({"date": "2027-03-01", "waist_cm": 79})
    records = repo.list_photos()
    with pytest.raises(ValueError, match="изображение"):
        restore_backup(repo, repo.data_dir, broken)
    assert repo.list_photos() == records
    assert len(list(store.root.iterdir())) == 2
    assert store.path(records[0]["filename"]).read_bytes() == original
    assert repo.list_measurements()[0]["waist_cm"] == 79

    with ZipFile(archive, "a") as duplicate:
        duplicate.writestr("../unexpected.txt", b"unrecognized")
    with pytest.raises(ValueError, match="Состав архива"):
        restore_backup(repo, repo.data_dir, archive)
    assert repo.list_photos() == records


def test_body_page_controls_and_same_pixel_scale(repo: Repository, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QDate
    from PySide6.QtWidgets import QApplication

    from gym_tracker.ui_body import BodyPage, common_scale, control_dates
    from gym_tracker.ui_common import stylesheet

    application = QApplication.instance() or QApplication([])
    page = BodyPage(repo)
    page.setStyleSheet(stylesheet("dark"))
    page.resize(1100, 680)
    page.show()
    application.processEvents()

    assert page.tabs.tabText(1) == "Фото"
    assert page.measurements.table.rowCount() == len(control_dates(QDate.currentDate().toPython()))
    page.measurements.day.setDate(QDate(2027, 1, 1))
    page.measurements.fields["weight_kg"].setText("82,5")
    page.measurements._save()
    assert repo.list_measurements()[0]["weight_kg"] == 82.5
    repo.set_setting("units", "imperial")
    page.refresh()
    assert page.measurements.fields["weight_kg"].text() == "181,88"
    page.measurements.fields["waist_cm"].setText("31,5")
    page.measurements._save()
    [record] = repo.list_measurements()
    assert record["weight_kg"] == 82.5
    assert math.isclose(record["waist_cm"], 80.01)

    first = tmp_path / "first.jpg"
    second = tmp_path / "second.png"
    image = Image.new("RGB", (240, 160), "#b173e6")
    exif = image.getexif()
    exif[274] = 6
    image.save(first, exif=exif)
    make_image(second, (320, 480))
    page.photos.store.add(first, "2027-01-01", "front")
    page.refresh()
    page.photos.store.add(second, "2027-02-01", "front")
    page.refresh()
    left, right = page.photos.comparison.images
    assert (left.width, left.height) == (160, 240)
    assert (right.width, right.height) == (320, 480)
    assert common_scale([(left.width, left.height), (right.width, right.height)], 160, 240) == 0.5
    page.close()
