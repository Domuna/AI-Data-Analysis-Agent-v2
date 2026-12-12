"""SQLite foundation for explicitly retained local CSV originals."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from workspace.csv_data import MAX_BYTES, Dataset, ParseConfig, identify
from workspace.session import display_filename

SCHEMA_VERSION = 2


class StorageError(RuntimeError):
    pass


@dataclass(frozen=True)
class RetainedDataset:
    dataset_id: str
    filename: str
    size_bytes: int
    retained_at: str


@dataclass(frozen=True)
class RetainedOriginal:
    filename: str
    payload: bytes
    config: ParseConfig


class WorkspaceStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path)
        try:
            with connection:
                connection.execute("PRAGMA secure_delete=ON")
                connection.execute("PRAGMA foreign_keys=ON")
                connection.execute("BEGIN IMMEDIATE")
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    connection.execute("""
                        CREATE TABLE retained_datasets (
                            dataset_id TEXT PRIMARY KEY NOT NULL,
                            content_sha256 TEXT NOT NULL,
                            parser_json TEXT NOT NULL,
                            filename TEXT NOT NULL,
                            size_bytes INTEGER NOT NULL CHECK(size_bytes > 0),
                            payload BLOB NOT NULL CHECK(length(payload) = size_bytes),
                            retained_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                        )
                    """)
                    version = 1
                if version == 1:
                    from workspace.workflow_storage import TABLES
                    for table in TABLES:
                        connection.execute(table)
                    connection.execute("PRAGMA user_version=2")
                elif version != SCHEMA_VERSION:
                    raise StorageError("本地数据库版本不受支持。请保留现有文件并检查应用版本。")
        except BaseException:
            connection.close()
            raise
        return connection

    def list_retained(self) -> list[RetainedDataset]:
        if not self.path.exists():
            return []
        with closing(self._connect()) as connection:
            records = connection.execute("""
                SELECT dataset_id, filename, size_bytes, retained_at FROM retained_datasets
                ORDER BY retained_at DESC, dataset_id
            """)
            return [RetainedDataset(*row) for row in records]

    def retain(self, dataset: Dataset, filename: str, payload: bytes) -> None:
        identity = identify(payload, dataset.identity.config)
        if identity != dataset.identity:
            raise StorageError("所选文件与当前数据集不匹配，未保存原始文件。")
        with closing(self._connect()) as connection, connection:
            connection.execute("""
                INSERT INTO retained_datasets
                    (dataset_id, content_sha256, parser_json, filename, size_bytes, payload)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(dataset_id) DO NOTHING
            """, (identity.dataset_id, identity.content_sha256, identity.config.canonical_json(),
                  display_filename(filename), identity.size_bytes, payload))

    def load(self, dataset_id: str) -> RetainedOriginal:
        if not self.path.exists():
            raise StorageError("找不到本机保留的数据集。")
        with closing(self._connect()) as connection:
            row = connection.execute("""
                SELECT filename, content_sha256, parser_json, payload FROM retained_datasets
                WHERE dataset_id = ? AND length(payload) BETWEEN 1 AND ?
            """, (dataset_id, MAX_BYTES)).fetchone()
        if row is None:
            raise StorageError("找不到本机保留的数据集，或其大小已超出当前限制。")
        filename, digest, parser_json, payload = row
        try:
            config = ParseConfig(**json.loads(parser_json))
            identity = identify(payload, config)
        except (TypeError, ValueError):
            raise StorageError("本机保留记录的内容或解析配置无效。") from None
        if identity.dataset_id != dataset_id or identity.content_sha256 != digest:
            raise StorageError("本机保留记录的指纹不匹配。")
        return RetainedOriginal(filename, payload, config)

    def delete(self, dataset_id: str) -> None:
        if self.path.exists():
            with closing(self._connect()) as connection, connection:
                connection.execute("DELETE FROM retained_datasets WHERE dataset_id = ?", (dataset_id,))


def default_store() -> WorkspaceStore:
    return WorkspaceStore(Path(__file__).resolve().parents[1] / ".workspace" / "workspace.sqlite3")
