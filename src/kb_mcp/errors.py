"""Structured errors returned to agents as `{code, message, hint, ...}`."""

from __future__ import annotations

from typing import Any


class KBError(Exception):
    """An anticipated failure with a machine-readable code and a recovery hint."""

    def __init__(self, code: str, message: str, hint: str | None = None, **data: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.data = data

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint:
            out["hint"] = self.hint
        out.update(self.data)
        return out


PROJECT_UNKNOWN = "PROJECT_UNKNOWN"
NOT_FOUND = "NOT_FOUND"
VERSION_CONFLICT = "VERSION_CONFLICT"
DUPLICATE = "DUPLICATE"
MISSING_HEADINGS = "MISSING_HEADINGS"
EDIT_MISMATCH = "EDIT_MISMATCH"
AMBIGUOUS_SECTION = "AMBIGUOUS_SECTION"
VALIDATION = "VALIDATION"
IO_ERROR = "IO_ERROR"
INTERNAL = "INTERNAL"
