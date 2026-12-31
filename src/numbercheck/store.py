"""The data in an in-memory DuckDB that cannot reach files, the network or its own settings."""

from __future__ import annotations

import threading
from decimal import Decimal
from typing import Any

import duckdb

from . import limits
from .data_model import Table
from .errors import NumberCheckError

ROW_NUMBER = "row in the file"


class QueryFailed(NumberCheckError):
    """A calculation could not be run. The number becomes "Can't be checked"."""


def qi(name: str) -> str:
    """Quote a table or column name."""
    return '"' + name.replace('"', '""') + '"'


def ql(value: object) -> str:
    """A value as it would be written in SQL. Only for showing a query, never for running it."""
    if isinstance(value, Decimal):
        return f"{value:f}"
    if isinstance(value, int):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


class Store:
    def __init__(self) -> None:
        self._con = duckdb.connect(":memory:")
        self._lock = threading.Lock()
        for setting in (
            f"memory_limit = '{limits.QUERY_MEMORY}'",
            "threads = 2",
            "TimeZone = 'UTC'",
            "preserve_insertion_order = true",
            "autoinstall_known_extensions = false",
            "autoload_known_extensions = false",
        ):
            self._con.execute(f"SET {setting}")

    def load(self, table: Table) -> None:
        """Load a normalised copy. Every type was decided before, so nothing is detected here."""
        kinds, names = [], []
        for i, column in enumerate(table.columns):
            if column.kind == "number":
                width = min(38, column.whole_digits + column.decimals)
                kinds.append(f"'c{i}': 'DECIMAL({width}, {column.decimals})'")
            else:
                kinds.append(f"'c{i}': '{'DATE' if column.kind == 'date' else 'VARCHAR'}'")
            names.append(f"c{i} AS {qi(column.name)}")
        kinds.append("'r': 'BIGINT'")
        names.append(f"r AS {qi(ROW_NUMBER)}")
        self._con.execute(
            f"CREATE TABLE {qi(table.name)} AS SELECT {', '.join(names)} FROM read_csv(?, "  # noqa: S608 - quoted names
            f"columns = {{{', '.join(kinds)}}}, header = false, auto_detect = false, delim = ',', "
            "quote = '\"', escape = '\"', nullstr = '', max_line_size = 20000000)",
            [table.path],
        )
        loaded = self.rows(f"SELECT count(*) FROM {qi(table.name)}")[0][0]  # noqa: S608
        if loaded != table.rows:
            raise NumberCheckError(
                "The data could not be loaded completely, so nothing was checked."
            )

    def lock(self) -> None:
        """No files, no network, no changed settings from here on. The order matters: once
        external access is off, only the file systems can still be disabled, and only then may
        the configuration be locked."""
        self._con.execute("SET enable_external_access = false")
        self._con.execute("SET disabled_filesystems = 'LocalFileSystem'")
        self._con.execute("SET lock_configuration = true")

    def rows(
        self, sql: str, params: list[Any] | None = None, seconds: float = limits.QUERY_SECONDS
    ) -> list[tuple[Any, ...]]:
        with self._lock:
            timer = threading.Timer(seconds, self._con.interrupt)
            timer.start()
            try:
                return self._con.execute(sql, params or []).fetchall()
            except duckdb.InterruptException as exc:
                raise QueryFailed("The calculation took too long and was stopped.") from exc
            except duckdb.OutOfMemoryException as exc:
                raise QueryFailed("The calculation needs too much memory.") from exc
            except duckdb.Error as exc:
                raise QueryFailed("The calculation could not be run on this data.") from exc
            finally:
                timer.cancel()

    def close(self) -> None:
        self._con.close()
