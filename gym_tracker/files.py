from __future__ import annotations

import json
import re
import shutil
import sqlite3
from contextlib import closing, suppress
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from PIL import Image, UnidentifiedImageError

from .storage import SCHEMA_VERSION, migrate_database

if TYPE_CHECKING:
    from .storage import Repository


PHOTO_ANGLES = {
    "front": "Спереди",
    "side": "Сбоку",
    "back": "Со спины",
    "other": "Дополнительное",
}
PHOTO_FORMATS = {
    "JPEG": ".jpg",
    "PNG": ".png",
    "WEBP": ".webp",
    "BMP": ".bmp",
    "TIFF": ".tiff",
}
PHOTO_FILENAME = re.compile(r"[0-9a-f]{32}\.(jpg|png|webp|bmp|tiff)\Z")
MANIFEST_NAME = "manifest.json"
DATABASE_NAME = "gym.sqlite3"
BACKUP_MANIFEST = {"format": "gym-tracker-backup", "version": 1}


class PhotoStore:
    def __init__(self, repository: Repository, data_dir: Path | None = None) -> None:
        self.repository = repository
        self.root = (data_dir or repository.data_dir) / "photos"

    def path(self, filename: str) -> Path:
        if not isinstance(filename, str) or not PHOTO_FILENAME.fullmatch(filename):
            raise ValueError("Недопустимое имя файла фотографии.")
        path = self.root / filename
        if path.is_symlink():
            raise ValueError("Недопустимая ссылка на файл фотографии.")
        return path

    def add(self, source: Path, day: str, angle: str, caption: str = "") -> int:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("Укажите дату в формате ГГГГ-ММ-ДД.")
        if angle not in PHOTO_ANGLES:
            raise ValueError("Выберите ракурс фотографии.")

        self.root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="photo-", dir=self.root) as temporary:
            staged = Path(temporary) / "original"
            shutil.copyfile(source, staged)
            extension = _photo_extension(staged)
            filename = uuid4().hex + extension
            destination = self.path(filename)
            staged.replace(destination)
            try:
                return self.repository.add_photo({
                    "date": day,
                    "angle": angle,
                    "filename": filename,
                    "original_name": source.name,
                    "caption": caption.strip(),
                })
            except Exception:
                with suppress(OSError):
                    destination.unlink(missing_ok=True)
                raise

    def delete(self, photo: dict) -> None:
        path = self.path(photo["filename"])
        self.repository.delete_photo(photo["id"])
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            raise OSError(
                f"Запись удалена, но файл удалить не удалось: {path}."
            ) from error


def _photo_extension(path: Path) -> str:
    try:
        with Image.open(path) as image:
            extension = PHOTO_FORMATS.get(image.format or "")
            if extension is None:
                raise ValueError("Поддерживаются JPEG, PNG, WebP, BMP и TIFF.")
            image.load()
            return extension
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise ValueError("Не удалось прочитать изображение.") from error


def _snapshot_photos(snapshot: sqlite3.Connection) -> list[tuple[int, str]]:
    return [
        (row[0], row[1])
        for row in snapshot.execute("SELECT id, filename FROM ProgressPhotos ORDER BY id")
    ]


def create_backup(
    repository: Repository,
    data_dir: Path,
    destination: Path,
) -> None:
    if repository.connection.in_transaction:
        raise ValueError("Завершите запись данных перед резервным копированием.")
    store = PhotoStore(repository, data_dir)
    target = destination.resolve()
    if target == repository.path.resolve() or target.is_relative_to(store.root.resolve()):
        raise ValueError("Выберите папку вне хранилища фотографий и базы данных.")
    target.parent.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(prefix=".gym-backup-", dir=target.parent) as temporary:
        directory = Path(temporary)
        database = directory / DATABASE_NAME
        archive_path = directory / "backup.zip"
        with closing(sqlite3.connect(database)) as snapshot:
            repository.connection.backup(snapshot)
            photos = _snapshot_photos(snapshot)

        with ZipFile(archive_path, "w") as archive:
            archive.writestr(MANIFEST_NAME, json.dumps(BACKUP_MANIFEST))
            archive.write(database, DATABASE_NAME, compress_type=ZIP_DEFLATED)
            for _, filename in photos:
                original = store.path(filename)
                if not original.is_file():
                    raise ValueError(f"В хранилище отсутствует фотография {filename}.")
                archive.write(original, f"photos/{filename}")
        archive_path.replace(target)


def restore_backup(
    repository: Repository,
    data_dir: Path,
    source: Path,
) -> None:
    if repository.connection.in_transaction:
        raise ValueError("Завершите запись данных перед восстановлением.")
    store = PhotoStore(repository, data_dir)
    store.root.mkdir(parents=True, exist_ok=True)
    old_filenames = [photo["filename"] for photo in repository.list_photos()]
    copied: list[Path] = []
    committed = False
    try:
        with TemporaryDirectory(prefix=".gym-restore-", dir=data_dir, ignore_cleanup_errors=True) as temporary:
            directory = Path(temporary)
            database = directory / DATABASE_NAME
            with ZipFile(source) as archive:
                _validate_manifest(archive)
                _extract_entry(archive, DATABASE_NAME, database)

                with closing(sqlite3.connect(database)) as snapshot:
                    snapshot.execute("PRAGMA trusted_schema = OFF")
                    _validate_database(repository.connection, snapshot)
                    photos = _snapshot_photos(snapshot)
                    expected = {MANIFEST_NAME, DATABASE_NAME}
                    for _, filename in photos:
                        store.path(filename)
                        expected.add(f"photos/{filename}")
                    if len(archive.infolist()) != len(expected) or set(archive.namelist()) != expected:
                        raise ValueError("Состав архива не соответствует базе данных.")

                    for photo_id, filename in photos:
                        staged = directory / filename
                        _extract_entry(archive, f"photos/{filename}", staged)
                        extension = _photo_extension(staged)
                        fresh = uuid4().hex + extension
                        new_file = store.path(fresh)
                        staged.replace(new_file)
                        copied.append(new_file)
                        snapshot.execute(
                            "UPDATE ProgressPhotos SET filename = ? WHERE id = ?",
                            (fresh, photo_id),
                        )
                    snapshot.commit()
                    snapshot.backup(repository.connection)
                    committed = True
    except (BadZipFile, NotImplementedError) as error:
        raise ValueError("Архив повреждён или имеет неверный формат.") from error
    finally:
        if not committed:
            for path in copied:
                with suppress(OSError):
                    path.unlink(missing_ok=True)

    for filename in old_filenames:
        with suppress(OSError, ValueError):
            store.path(filename).unlink(missing_ok=True)


def _validate_manifest(archive: ZipFile) -> None:
    try:
        manifest = archive.getinfo(MANIFEST_NAME)
        if (
            manifest.file_size <= 4096
            and not manifest.flag_bits & 1
            and json.loads(archive.read(manifest)) == BACKUP_MANIFEST
        ):
            return
    except (KeyError, ValueError):
        pass
    raise ValueError("Неизвестный формат резервной копии.")


def _extract_entry(archive: ZipFile, name: str, destination: Path) -> None:
    try:
        entry = archive.getinfo(name)
        if entry.flag_bits & 1:
            raise ValueError("Резервная копия защищена паролем.")
        with archive.open(entry) as member, destination.open("wb") as target:
            shutil.copyfileobj(member, target)
    except KeyError as error:
        raise ValueError(f"В архиве отсутствует {name}.") from error


def _validate_database(current: sqlite3.Connection, snapshot: sqlite3.Connection) -> None:
    version = snapshot.execute("PRAGMA user_version").fetchone()[0]
    if not 1 <= version <= SCHEMA_VERSION:
        raise ValueError("Версия базы данных в архиве не поддерживается.")
    if snapshot.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("База данных в архиве повреждена.")
    if snapshot.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("В базе данных архива нарушены связи между записями.")

    schema = "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    current_schema = {tuple(row) for row in current.execute(schema)}
    snapshot_schema = set(snapshot.execute(schema))
    if version < SCHEMA_VERSION:
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as expected:
            migrate_database(expected, target=version)
            if snapshot_schema != set(expected.execute(schema)):
                raise ValueError("Структура старой базы данных в архиве не соответствует приложению.")
        migrate_database(snapshot)
        snapshot_schema = set(snapshot.execute(schema))
    if current_schema != snapshot_schema:
        raise ValueError("Структура базы данных в архиве не соответствует приложению.")
