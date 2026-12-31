"""Every limit in one place. They are checked before parsing wherever that is possible."""

from __future__ import annotations

MB = 1024 * 1024

REPORT_BYTES = 20 * MB
DATA_BYTES = 100 * MB
SETUP_BYTES = 256 * 1024
RESULT_BYTES = 100 * MB
PAGES = 300
NUMBERS = 1_500
ROWS = 1_000_000
COLUMNS = 500
CELL_CHARS = 32_767  # the longest text Excel itself allows in a cell
REPORT_CHARS = 5_000_000

# .docx and .xlsx are zip files
ZIP_ENTRIES = 5_000
ZIP_UNPACKED_BYTES = 600 * MB
ZIP_RATIO = 200  # Office files usually compress 5 to 20 times
ZIP_RATIO_FROM = 5 * MB  # small, very regular parts can compress more without being a threat

PARSE_SECONDS = 90
PARSE_MEMORY_BYTES = 2048 * MB
QUERY_SECONDS = 20
QUERY_MEMORY = "1GB"

# What is sent to Claude
NUMBERS_PER_PART = 50
VALUES_SENT = 30  # a text column with more different values than this sends none of them
VALUE_LENGTH_SENT = 80
QUESTIONS_PER_PART = 100
