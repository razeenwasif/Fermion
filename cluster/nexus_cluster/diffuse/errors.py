"""What a failed node reports, without importing PyTorch: the `error` event's codes are invalid, missing_model, oom
and internal."""
from __future__ import annotations


class Cancelled(Exception):
    pass


class NodeError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def classify(e: BaseException) -> tuple[str, str, str]:
    """("cancelled" | "error", code, message) for an exception raised while running a node."""
    if isinstance(e, Cancelled):
        return "cancelled", "", ""
    if isinstance(e, NodeError):
        return "error", e.code, str(e)
    if type(e).__name__ == "OutOfMemoryError" or "out of memory" in str(e).lower():
        return "error", "oom", "the GPU ran out of memory: try a smaller size or batch, or stop the model being served"
    if isinstance(e, FileNotFoundError):
        return "error", "missing_model", str(e)
    return "error", "internal", f"{type(e).__name__}: {e}"
