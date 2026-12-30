"""CSV and Excel intake (brief section 8.1): parse a file into events, one row per response.

Only values are read: formulas are never evaluated (`data_only`), macro workbooks are refused, and the
archive is checked for absurd expansion before it is opened.
"""

import csv
import hashlib
import io
import json
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import PurePosixPath
from typing import Any
from zoneinfo import ZoneInfo

from openpyxl import load_workbook

from pipeline_common.config.sources import SourceConfig
from receiver.verify import Rejected

MAX_UNCOMPRESSED = 200 * 1024 * 1024
MAX_ROWS = 100_000
TYPES = {
    ".csv": frozenset({"text/csv", "application/csv", "application/vnd.ms-excel", "text/plain"}),
    ".xlsx": frozenset({"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}),
}


@dataclass(frozen=True)
class Row:
    response_id: str
    submitted_at: datetime
    payload: dict[str, Any]

    @property
    def content_hash(self) -> str:
        body = json.dumps(self.payload, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(body.encode()).hexdigest()[:24]


@dataclass(frozen=True)
class Parsed:
    rows: list[Row]
    skipped: int  # rows without a response id or a readable date


def check_type(filename: str, content_type: str) -> str:
    """The extension, when both it and the MIME type are allowed; else 415."""
    extension = PurePosixPath(filename).suffix.lower()
    mime = content_type.split(";")[0].strip().lower()
    if extension not in TYPES or mime not in TYPES[extension]:
        raise Rejected(415, "unsupported_file_type")
    return extension


def _csv_table(body: bytes) -> list[list[Any]]:
    try:
        content = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Rejected(400, "not_utf8") from None
    try:
        dialect = csv.Sniffer().sniff(content[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return [list(row) for row in csv.reader(io.StringIO(content), dialect)]


def _xlsx_table(body: bytes) -> list[list[Any]]:
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            if sum(i.file_size for i in archive.infolist()) > MAX_UNCOMPRESSED:
                raise Rejected(413, "workbook_too_large")
            if any(i.filename.lower().endswith("vbaproject.bin") for i in archive.infolist()):
                raise Rejected(415, "macros_not_allowed")
        book = load_workbook(io.BytesIO(body), read_only=True, data_only=True)
    except Rejected:
        raise
    except Exception:  # openpyxl raises many types for a broken file
        raise Rejected(400, "unreadable_workbook") from None
    sheet = book.worksheets[0]
    return [list(row) for row in sheet.iter_rows(values_only=True)]


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime | date):
        return value.isoformat()
    return str(value).strip()


def _moment(value: Any, timezone: str) -> datetime | None:
    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = datetime.fromisoformat(_text(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    return moment if moment.tzinfo else moment.replace(tzinfo=ZoneInfo(timezone))


def parse_file(body: bytes, extension: str, source: SourceConfig, survey_id: str) -> Parsed:
    table = _csv_table(body) if extension == ".csv" else _xlsx_table(body)
    if not table:
        raise Rejected(400, "empty_file")
    header = [_text(cell) for cell in table[0]]
    id_column = source.columns.get("response_id", "response_id")
    date_column = source.columns.get("submitted_at", "submitted_at")
    language_column = source.columns.get("language", "language")
    if id_column not in header or date_column not in header:
        raise Rejected(400, "missing_id_or_date_column")
    if len(table) - 1 > MAX_ROWS:
        raise Rejected(413, "too_many_rows")
    special = {id_column, date_column, language_column, *source.drop_columns}
    nulls = set(source.null_values)
    rows: list[Row] = []
    skipped = 0
    for values in table[1:]:
        cells = dict(zip(header, values, strict=False))
        if not any(_text(v) for v in cells.values()):
            continue
        response_id = _text(cells.get(id_column))
        moment = _moment(cells.get(date_column), source.timezone)
        if not response_id or moment is None:
            skipped += 1
            continue
        stamp = moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        answers = {
            name: _text(value)
            for name, value in cells.items()
            if name and name not in special and _text(value) not in nulls
        }
        payload = {
            "event": "file_row",
            "data": {
                "id": response_id,
                "surveyId": survey_id,
                "finished": True,
                "createdAt": stamp,
                "updatedAt": stamp,
                "language": _text(cells.get(language_column)) or None,
                "meta": {},
                "data": answers,
            },
        }
        rows.append(Row(response_id, moment, payload))
    return Parsed(rows, skipped)
