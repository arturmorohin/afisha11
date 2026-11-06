# Сервер «Афиша 11» (этап 4)

Статус: не начат. Здесь появится сервер на FastAPI; база данных и описание всех методов уже готовы.

## План

Состав и правила описаны в техническом задании (`../tz/ТЗ_Афиша11.docx`, разделы 4.1 и 4.7, приложения Г и Д):

* `app/` — `api` (маршруты по ролям), `schemas` (модели pydantic), `services` (бизнес-логика), `db` (доступ к PostgreSQL ролью `afisha_app`),
  `integrations` (KudaGo, OpenStreetMap Nominatim, Open-Meteo), `core` (настройки, безопасность, журналы), `jobs` (фоновые задачи);
* 138 методов REST API; документация OpenAPI 3.1 формируется автоматически (`/docs`, `/redoc`, `openapi.json`);
* `tests/` — pytest с TestClient FastAPI; цель — покрытие строк сервисного слоя не ниже 70 %;
* `requirements.txt` — fastapi, uvicorn, pydantic, psycopg, argon2-cffi, python-jose[cryptography], requests.

Настройки задаются переменными окружения, их перечень — в `../.env.example`. Установка базы данных — `../db/README.md`.
