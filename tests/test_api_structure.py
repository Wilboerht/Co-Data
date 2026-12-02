from __future__ import annotations

import ast
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from codata import api_server
from codata.db import Database
from codata.persistence import Database as PersistenceDatabase



class ApiStructureTests(unittest.TestCase):
    def test_route_contract_matches_baseline(self):
        baseline = json.loads(
            (Path(__file__).parent / "fixtures" / "api_routes.json").read_text(
                encoding="utf-8"
            )
        )
        expected = {
            (entry["path"].replace("{full_path:path}", "{full_path}"), method.lower())
            for entry in baseline
            for method in entry["methods"]
        }
        http_methods = {
            "get",
            "put",
            "post",
            "delete",
            "options",
            "head",
            "patch",
            "trace",
        }
        schema = api_server.app.openapi()
        actual = {
            (path, method)
            for path, path_item in schema["paths"].items()
            for method in path_item
            if method in http_methods
        }
        self.assertEqual(actual, expected)

    def test_compatibility_modules_do_not_define_routes(self):
        for name in ("api_server.py", "db.py"):
            path = Path(__file__).resolve().parents[1] / "src" / "codata" / name
            tree = ast.parse(path.read_text(encoding="utf-8"))
            route_decorators = []
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for decorator in node.decorator_list:
                    if (
                        isinstance(decorator, ast.Call)
                        and isinstance(decorator.func, ast.Attribute)
                        and isinstance(decorator.func.value, ast.Name)
                        and decorator.func.value.id in {"app", "router"}
                    ):
                        route_decorators.append(decorator)
            self.assertFalse(route_decorators, name)

    def test_openapi_operation_ids_are_unique(self):
        schema = api_server.app.openapi()
        operation_ids = [
            operation["operationId"]
            for path_item in schema["paths"].values()
            for operation in path_item.values()
            if isinstance(operation, dict) and "operationId" in operation
        ]
        self.assertEqual(len(operation_ids), len(set(operation_ids)))
        self.assertIn("get", schema["paths"]["/api/email/unsubscribe"])
        self.assertIn("post", schema["paths"]["/api/email/unsubscribe"])

    def test_database_is_shared_by_both_import_paths(self):
        self.assertIs(Database, PersistenceDatabase)


if __name__ == "__main__":
    unittest.main()
