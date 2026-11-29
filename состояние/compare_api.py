"""Сверка маршрутов ТЗ (tz/doc/tz_api.py) с генерируемой схемой FastAPI.

Запуск из корня: cd server && python ../состояние/compare_api.py
Это проверка наличия метода и формы пути, не проверка поведения и прав.
"""
import csv
import importlib.util
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
spec = importlib.util.spec_from_file_location("tz_api", ROOT / "tz/doc/tz_api.py")
tz_api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tz_api)

from app.core.config import load_settings  # noqa: E402
from app.main import create_app  # noqa: E402


def shape(path):
    return re.sub(r"\{[^}]+\}", "{}", path.removeprefix("/api/v1"))


with tempfile.TemporaryDirectory(prefix="afisha-openapi-") as tmp:
    settings = load_settings({"AFISHA_DB_DSN": "postgresql://unused/unused", "AFISHA_SECRET_KEY": "not-used",
                              "AFISHA_JWT_SECRET": "not-used-for-signing", "AFISHA_LOG_DIR": tmp})
    app = create_app(settings)
    paths = app.openapi()["paths"]
    actual = {(method.upper(), shape(path)) for path, methods in paths.items() for method in methods
              if method.lower() in {"get", "post", "put", "patch", "delete"}}
    # Swagger, ReDoc и OpenAPI скрыты из самой схемы, проверяем регистрацию маршрутов приложения отдельно.
    routes = {(method, shape(route.path)) for route in app.routes for method in getattr(route, "methods", set())}
    out = ROOT / "состояние/API_OpenAPI.csv"
    missing = []
    with out.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["№_ТЗ", "Раздел", "Метод", "Путь", "Описание", "Сверка_OpenAPI"])
        for number, ep in enumerate(tz_api.EP, 1):
            paths_expected = [p.strip() for p in ep["path"].split(",")]
            available = routes if number == 6 else actual
            present = all((ep["method"], shape(p)) in available for p in paths_expected)
            writer.writerow([number, ep["group"], ep["method"], ep["path"], ep["summary"], "найден" if present else "отсутствует"])
            if not present:
                missing.append((number, ep["method"], ep["path"]))
    print("OpenAPI: %d путей, %d операций; требований ТЗ: %d; отсутствуют: %d" %
          (len(paths), len(actual), len(tz_api.EP), len(missing)))
    for number, method, path in missing:
        print(number, method, path)
    print("Результат:", out)
