"""Turn pandas and numpy values into plain JSON-compatible Python values."""
from __future__ import annotations

import math
import sys
from datetime import date, datetime, time
from typing import Any


def plain(value: Any) -> Any:
    """Convert nested results; DataFrames become a list of rows.

    Timestamps at midnight become YYYY-MM-DD, which is what most tools expect.
    Unknown objects are returned unchanged for the caller's own validation.
    """
    # Nothing to convert if the library was never imported.
    pandas, numpy = sys.modules.get("pandas"), sys.modules.get("numpy")
    if pandas is not None:
        if value is pandas.NaT or value is pandas.NA:
            return None
        if isinstance(value, pandas.DataFrame):
            # A named index (for example after groupby) is data; a row number is not.
            if any(name is not None for name in value.index.names):
                value = value.reset_index()
            return [plain(row) for row in value.to_dict("records")]
        if isinstance(value, pandas.Series):
            return plain(value.to_dict())
        if isinstance(value, (pandas.Index, pandas.Categorical)):
            return [plain(item) for item in value]
    if numpy is not None:
        if isinstance(value, numpy.ndarray):
            return [plain(item) for item in value] if value.ndim else plain(value.item())
        if isinstance(value, numpy.datetime64) and pandas is not None:
            return plain(pandas.Timestamp(value))
        if isinstance(value, numpy.generic):
            return plain(value.item())
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == time() and value.tzinfo is None else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {_key(key): plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [plain(item) for item in value]
    return value


def _key(key: Any) -> Any:
    if isinstance(key, tuple):  # Grouping by several columns.
        return "/".join(str(plain(part)) for part in key)
    key = plain(key)
    return key if isinstance(key, (str, int, float, bool)) or key is None else str(key)


def differences(expected: Any, actual: Any, where: str = "result") -> list[str]:
    """Describe where two plain values differ, allowing tiny rounding differences."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        found = [f"{where}.{key} is missing" for key in sorted(map(str, expected.keys() - actual.keys()))]
        found += [f"{where}.{key} is new" for key in sorted(map(str, actual.keys() - expected.keys()))]
        for key in expected.keys() & actual.keys():
            found += differences(expected[key], actual[key], f"{where}.{key}")
        return found
    if isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            return [f"{where} has {len(actual)} items instead of {len(expected)}"]
        return [item for index, pair in enumerate(zip(expected, actual))
                for item in differences(*pair, f"{where}[{index}]")]
    numbers = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (expected, actual))
    if numbers and (math.isclose(expected, actual, rel_tol=1e-6, abs_tol=1e-9)
                    or math.isnan(expected) and math.isnan(actual)):
        return []
    if not numbers and type(expected) is type(actual) and expected == actual:
        return []
    return [f"{where} is {actual!r} instead of {expected!r}"]
