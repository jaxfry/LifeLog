"""Sandbox child: the ONLY process that executes extension code (AY).

Invoked by ``app.loader.runner`` as ``python -I _sandbox_child.py <server_dir>``.
Isolated mode (-I) ignores PYTHON* env and user site; the parent passes a
scrubbed environment (no DATABASE_URL / SECRET_KEY / provider keys), a
throwaway cwd/HOME, and exactly one connection's config+secrets on stdin.
The result is written as JSON to fd 3 so extension prints cannot corrupt
or forge the protocol channel. This file must never import ``app.*``
(that would pull settings/DB config into the sandbox); ``lifelog_sdk``
is the only LifeLog package extensions may use.
"""

import asyncio
import importlib.util
import inspect
import json
import os
import sys


def _jsonable(value):
    # PollPage / dataclass-ish results: prefer model_dump, else str().
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump(mode="json")
    return str(value)


_RESULT_FD = 3


def _emit(payload: dict) -> None:
    data = json.dumps(payload, default=_jsonable).encode()
    view = memoryview(data)
    while view:
        view = view[os.write(_RESULT_FD, view):]


def main() -> int:
    global _RESULT_FD
    server_dir = sys.argv[1]
    _RESULT_FD = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    if server_dir not in sys.path:
        sys.path.insert(0, server_dir)
    request = json.loads(sys.stdin.buffer.read() or b"{}")
    try:
        path = request["module_path"]
        spec = importlib.util.spec_from_file_location(
            f"lifelog_extension.{request['extension_id']}", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Unable to load {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        fn = getattr(module, request["function"], None)
        if fn is None:
            raise AttributeError(
                f"Extension {request['extension_id']} has no "
                f"{request['function']!r} function")
        if request.get("require_async") and not inspect.iscoroutinefunction(fn):
            raise ValueError("Source does not provide an async lookup capability")
        result = fn(*request.get("args", []))
        if inspect.isawaitable(result):
            result = asyncio.run(result)
        _emit({"ok": True, "result": result})
    except BaseException as exc:
        _emit({"ok": False, "error_type": type(exc).__name__,
               "error": str(exc)[:2000],
               "retry_after_seconds": getattr(exc, "retry_after_seconds", None)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
