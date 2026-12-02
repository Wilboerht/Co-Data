from __future__ import annotations

import sys
import types

from .http_api import common
from .http_api.app import app, main
from .http_api.common import ENV_PATH, _iter_export_items, _iter_lead_export_rows, get_db, settings


class _ApiServerModule(types.ModuleType):
    @property
    def settings(self):
        return common.settings

    @settings.setter
    def settings(self, value):
        common._settings_holder[0] = value

    @property
    def ENV_PATH(self):
        return common.ENV_PATH

    @ENV_PATH.setter
    def ENV_PATH(self, value):
        common._env_holder[0] = value


sys.modules[__name__].__class__ = _ApiServerModule

__all__ = ["app", "main", "settings", "ENV_PATH", "get_db", "_iter_export_items", "_iter_lead_export_rows"]


if __name__ == "__main__":
    main()
