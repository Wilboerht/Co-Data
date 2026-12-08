# ruff: noqa: F401,F403
from __future__ import annotations

import logging
import threading
from contextvars import ContextVar
from typing import Any
from functools import wraps

from ..config import PROJECT_ROOT, Settings, load_settings, runtime_env_path

settings = load_settings(require_credentials=False)
ENV_PATH = runtime_env_path()
FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"
settings_update_lock = threading.Lock()
maintenance_logger = logging.getLogger("codata.maintenance")


def serialized_settings_update(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with settings_update_lock:
            return fn(*args, **kwargs)

    return wrapped


_settings_holder = [settings]


class _SettingsProxy:
    def __getattr__(self, name):
        return getattr(_settings_holder[0], name)

    def __setattr__(self, name, value):
        setattr(_settings_holder[0], name, value)


settings = _SettingsProxy()
_env_holder = [ENV_PATH]


class _PathProxy:
    def __fspath__(self):
        return str(_env_holder[0])

    def __str__(self):
        return str(_env_holder[0])

    def __getattr__(self, name):
        return getattr(_env_holder[0], name)

    def __eq__(self, other):
        return _env_holder[0] == other


ENV_PATH = _PathProxy()


def get_settings():
    return _settings_holder[0]


def set_settings(value):
    _settings_holder[0] = value


_ROUND_NAMES_VISIBLE: ContextVar[bool] = ContextVar(
    "codata_round_names_visible", default=False
)


def _round_names_visible() -> bool:
    return _ROUND_NAMES_VISIBLE.get()


def _set_round_names_visibility(user: dict[str, Any] | None) -> None:
    _ROUND_NAMES_VISIBLE.set(
        bool(user and (user.get("role") == "admin" or user.get("can_collect")))
    )

__all__ = [name for name in globals() if not name.startswith("__")]
