"""API error type and safe error rendering (no stack traces, no internals)."""

from __future__ import annotations


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details or {}

    def body(self) -> dict:
        return {"error": {"code": self.code, "message": self.message, **({"details": self.details} if self.details else {})}}


def not_found(what: str) -> ApiError:
    return ApiError(404, "not_found", f"{what} not found")


def conflict(msg: str, code: str = "conflict") -> ApiError:
    return ApiError(409, code, msg)


def bad_request(msg: str, code: str = "bad_request", details: dict | None = None) -> ApiError:
    return ApiError(400, code, msg, details)
