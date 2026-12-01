#!/usr/bin/env python3
"""Воспроизводимое сохранение схемы FastAPI без запуска lifespan и БД.

Запуск из корня репозитория, в уже подготовленном venv из server/requirements.txt:
    python server/tools/generate_openapi.py --output server/openapi.json
    python server/tools/generate_openapi.py --check server/openapi.json

--check не меняет файл и завершает процесс с ненулевым кодом при расхождении.
Не обращается к реальной БД, не использует пользовательское окружение для настроек.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

SERVER = Path(__file__).resolve().parents[1]


def canonical(schema):
    """Один UTF-8 JSON с устойчивым порядком ключей и завершающим переводом строки."""
    return (json.dumps(schema, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n').encode('utf-8')


def generate():
    # Импорт и построение приложения отделены от lifespan: create_app() регистрирует
    # маршруты, подключение к БД и фоновые задачи находятся только в lifespan.
    os.environ['AFISHA_NO_AUTOAPP'] = '1'
    sys.path.insert(0, str(SERVER))
    from app.core.config import Settings
    from app.main import create_app

    with tempfile.TemporaryDirectory(prefix='afisha-openapi-') as tmp:
        settings = Settings(
            db_dsn='postgresql+psycopg://unused@/unused?host=/nonexistent',
            secret_key='synthetic-openapi-secret',
            jwt_secret='synthetic-openapi-jwt-secret',
            log_dir=str(Path(tmp) / 'logs'),
            data_dir=str(Path(tmp) / 'data'),
            scheduler_enabled=False,
        )
        return canonical(create_app(settings).openapi())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--output', type=Path, help='путь для записи сформированной схемы')
    mode.add_argument('--check', type=Path, help='сравнить сохранённую схему с приложением')
    args = parser.parse_args(argv)
    result = generate()
    if args.check is not None:
        try:
            # Сравнение семантики JSON, а не пробелов или порядка ключей.
            stored = json.loads(args.check.read_bytes())
        except (OSError, ValueError) as exc:
            print('Не удалось прочитать сохранённую схему:', type(exc).__name__, file=sys.stderr)
            return 1
        if stored != json.loads(result):
            print('Сохранённая схема отличается от схемы приложения', file=sys.stderr)
            return 1
        print('Сохранённая схема совпадает со схемой приложения')
    else:
        args.output.write_bytes(result)
        print('Схема записана:', args.output)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
