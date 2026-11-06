# -*- coding: utf-8 -*-
"""
Спецификация REST API «Афиша 11» (сервер FastAPI) и матрица прав доступа.
Доступ: «-» без входа; «U» любой вошедший пользователь; «O» организатор (только свои данные) и администратор;
«M» модератор и администратор; «A» только администратор.
"""
from collections import OrderedDict

GROUPS = OrderedDict([
    ("svc", ("Служебные", "Проверки работоспособности, версия, документация, обновление клиента, справочники.")),
    ("auth", ("Аутентификация и профиль", "Регистрация, вход, двухфакторная проверка, сессии, профиль, интересы.")),
    ("cat", ("Афиша: каталог, площадки, погода, геокодирование", "Публичная часть: поиск и просмотр мероприятий и площадок.")),
    ("me", ("Личные данные пользователя", "Избранное, подписки, рекомендации, уведомления, сохранённые фильтры.")),
    ("ord", ("Заказы и билеты", "Оформление заказа с резервом, оплата, отмена и возврат, электронные билеты, проход по билету.")),
    ("rev", ("Отзывы и модерация", "Отзывы покупателей и очередь модератора.")),
    ("org", ("Организатор: мероприятия", "Редактор мероприятий, типы билетов, публикация, корзина, продажи.")),
    ("dic", ("Справочники", "Категории, интересы, площадки, города с проверкой ссылок.")),
    ("io", ("Импорт, экспорт, шаблоны, задачи", "Мастера импорта и экспорта, шаблоны, фоновые задачи с прогрессом.")),
    ("adm", ("Администрирование", "Пользователи, роли, внешние API, кеш, синхронизация, аудит, журналы, настройки.")),
    ("sync", ("Синхронизация клиента", "Отправка накопленных офлайн-изменений и получение изменений сервера.")),
])

EP = []


def ep(group, method, path, summary, access, screens="", db=""):
    EP.append(dict(group=group, method=method, path=path, summary=summary, access=access, screens=screens, db=db))


# ---------------------------------------------------------------------------------------------------- служебные
ep("svc", "GET", "/health", "Проверка работоспособности процесса (liveness)", "-", "E500", "—")
ep("svc", "GET", "/health/ready", "Готовность: соединение с БД, версия схемы, состояние планировщика", "-", "F33", "schema_migration")
ep("svc", "GET", "/version", "Версия API, версия схемы БД, минимально допустимая версия клиента", "-", "", "schema_migration")
ep("svc", "GET", "/app/update", "Проверка обновления клиента: версия, платформа, ссылка, SHA-256, обязательность", "-", "", "— (манифест обновлений)")
ep("svc", "GET", "/dictionaries", "Города, категории, интересы, роли одним ответом (ETag, кеш клиента)", "-", "F02, F06, F23, F25", "city, category, interest, user_role")
ep("svc", "GET", "/docs, /redoc, /openapi.json", "Swagger UI, ReDoc и схема OpenAPI 3.1", "-", "", "—")

# ---------------------------------------------------------------------------------------------------- аутентификация
ep("auth", "POST", "/auth/register", "Регистрация: создаёт пользователя с ролью user, возвращает токены", "-", "F02",
   "user_account, user_role, user_session, audit_log")
ep("auth", "POST", "/auth/login", "Вход по логину или e-mail и паролю; для 2FA возвращает challenge_token", "-", "F01",
   "fn_register_login_attempt, user_account, user_session")
ep("auth", "POST", "/auth/2fa/verify", "Подтверждение входа кодом TOTP (challenge_token + код)", "-", "F03", "user_account, user_session")
ep("auth", "POST", "/auth/refresh", "Обновление пары токенов; повторное использование refresh-токена завершает сессию", "U", "", "user_session")
ep("auth", "POST", "/auth/logout", "Завершение текущей сессии", "U", "F23", "user_session")
ep("auth", "POST", "/auth/password", "Смена пароля: текущий + новый; остальные сессии завершаются", "U", "F04", "user_account, user_session")
ep("auth", "GET", "/me", "Профиль, роль, права, настройки интерфейса", "U", "F23", "user_account, user_role")
ep("auth", "PATCH", "/me", "Изменение ФИО, e-mail, телефона, города, даты рождения, языка, типов уведомлений", "U", "F23", "user_account")
ep("auth", "GET", "/me/sessions", "Активные сессии: устройство, IP, время входа", "U", "F23", "user_session")
ep("auth", "DELETE", "/me/sessions/{id}", "Завершить выбранную сессию", "U", "F23", "user_session")
ep("auth", "POST", "/me/sessions/revoke-others", "Завершить все сессии, кроме текущей", "U", "F23", "user_session")
ep("auth", "GET", "/me/interests", "Интересы пользователя с весами 1–5", "U", "F23, F10", "user_interest, interest")
ep("auth", "PUT", "/me/interests", "Заменить набор интересов (пересчёт рекомендаций)", "U", "F23", "user_interest, fn_refresh_recommendations")
ep("auth", "POST", "/me/2fa/setup", "Начать подключение 2FA: секрет и адрес otpauth://", "U", "F23", "user_account")
ep("auth", "POST", "/me/2fa/enable", "Подтвердить подключение 2FA кодом", "U", "F23", "user_account")
ep("auth", "POST", "/me/2fa/disable", "Отключить 2FA (пароль и код; для роли admin запрещено)", "U", "F23", "user_account")

# ---------------------------------------------------------------------------------------------------- каталог
ep("cat", "GET", "/home", "Главная: ближайшие, популярные, рекомендации, подборки по категориям", "-", "F05", "v_event_catalog, recommendation")
ep("cat", "GET", "/events", "Каталог: поиск q, фильтры, сортировка, страницы", "-", "F06", "v_event_catalog (tsvector, pg_trgm)")
ep("cat", "GET", "/events/{id}", "Карточка мероприятия: площадка, интересы, рейтинг, источник и время данных", "-", "F07", "v_event_catalog, venue, event_interest")
ep("cat", "GET", "/events/{id}/ticket-types", "Типы билетов с актуальными остатками и ограничениями", "-", "F07, F13", "ticket_type")
ep("cat", "GET", "/events/{id}/reviews", "Одобренные отзывы мероприятия", "-", "F07", "review")
ep("cat", "GET", "/events/{id}/weather", "Прогноз погоды на дату мероприятия (Open-Meteo, из кеша)", "-", "F07", "api_cache, api_request_log")
ep("cat", "GET", "/venues", "Площадки: поиск, город, рейтинг", "-", "F08", "venue, v_venue_rating")
ep("cat", "GET", "/venues/{id}", "Карточка площадки", "-", "F09", "venue, v_venue_rating")
ep("cat", "GET", "/venues/{id}/events", "Ближайшие мероприятия площадки", "-", "F09", "v_event_catalog")
ep("cat", "GET", "/geo/search", "Поиск координат по адресу (Nominatim, кеш 30 суток)", "O", "F30", "api_cache, api_request_log")

# ---------------------------------------------------------------------------------------------------- личные данные
ep("me", "GET", "/me/favorites", "Избранные мероприятия", "U", "F11", "favorite, v_event_catalog")
ep("me", "PUT", "/me/favorites/{event_id}", "Добавить в избранное (идемпотентно)", "U", "F06, F07, F11", "favorite")
ep("me", "DELETE", "/me/favorites/{event_id}", "Убрать из избранного", "U", "F06, F07, F11", "favorite")
ep("me", "GET", "/me/subscriptions", "Подписки: категория, интерес, площадка, организатор", "U", "F12", "subscription")
ep("me", "POST", "/me/subscriptions", "Создать подписку (ровно одна цель)", "U", "F12", "subscription")
ep("me", "PATCH", "/me/subscriptions/{id}", "Включить или выключить подписку", "U", "F12", "subscription")
ep("me", "DELETE", "/me/subscriptions/{id}", "Удалить подписку", "U", "F12", "subscription")
ep("me", "GET", "/me/recommendations", "Персональные рекомендации с обоснованием", "U", "F05, F10", "fn_recommend_events, recommendation")
ep("me", "POST", "/me/recommendations/refresh", "Пересчитать рекомендации", "U", "F10", "fn_refresh_recommendations")
ep("me", "POST", "/me/recommendations/{event_id}/dismiss", "Скрыть рекомендацию («Не интересно»)", "U", "F10", "recommendation")
ep("me", "GET", "/me/notifications", "Журнал уведомлений, фильтр «непрочитанные»", "U", "F22", "notification")
ep("me", "GET", "/me/notifications/unread-count", "Число непрочитанных для значка в шапке", "U", "F22", "notification")
ep("me", "POST", "/me/notifications/{id}/read", "Отметить прочитанным", "U", "F22", "notification")
ep("me", "POST", "/me/notifications/read-all", "Отметить все прочитанными", "U", "F22", "notification")
ep("me", "GET", "/me/filters", "Сохранённые фильтры экрана (параметр screen)", "U", "F06", "saved_filter")
ep("me", "POST", "/me/filters", "Сохранить фильтр", "U", "F06", "saved_filter")
ep("me", "DELETE", "/me/filters/{id}", "Удалить сохранённый фильтр", "U", "F06", "saved_filter")

# ---------------------------------------------------------------------------------------------------- заказы и билеты
ep("ord", "POST", "/orders", "Создать заказ и зарезервировать билеты (items: тип, количество)", "U", "F13", "fn_create_order")
ep("ord", "GET", "/orders", "Мои заказы: статус, период, страницы", "U", "F16", "v_order_summary")
ep("ord", "GET", "/orders/{id}", "Заказ: позиции, статус, остаток резерва", "U", "F15, F17", "v_order_summary, order_item")
ep("ord", "POST", "/orders/{id}/pay", "Оплата через шлюз-заглушку; при успехе выпускаются билеты", "U", "F14", "fn_pay_order")
ep("ord", "POST", "/orders/{id}/cancel", "Отмена нового заказа или возврат оплаченного", "U", "F14, F17", "fn_cancel_order")
ep("ord", "GET", "/tickets", "Мои билеты: действующие, использованные, аннулированные", "U", "F18", "v_user_ticket")
ep("ord", "GET", "/tickets/{id}", "Электронный билет: код, мероприятие, место, статус", "U", "F19", "v_user_ticket")
ep("ord", "POST", "/organizer/tickets/scan", "Проход по билету: valid → used (только мероприятия организатора)", "O", "", "ticket, status_transition")

# ---------------------------------------------------------------------------------------------------- отзывы
ep("rev", "GET", "/me/reviews", "Мои отзывы со статусами модерации", "U", "F20", "review")
ep("rev", "PUT", "/events/{id}/reviews/me", "Создать или изменить свой отзыв (после покупки и начала мероприятия)", "U", "F21", "review, fn_review_check_purchase")
ep("rev", "DELETE", "/events/{id}/reviews/me", "Удалить свой отзыв (мягкое удаление)", "U", "F20", "review, fn_refresh_event_rating")
ep("rev", "GET", "/moderation/reviews", "Очередь модерации: статус, мероприятие, период", "M", "F31", "v_review_queue")
ep("rev", "GET", "/moderation/reviews/{id}", "Отзыв на проверке с контекстом", "M", "F32", "review, event")
ep("rev", "POST", "/moderation/reviews/{id}/decision", "Решение: approved или rejected (с причиной)", "M", "F32", "review, fn_review_after_write")

# ---------------------------------------------------------------------------------------------------- организатор
ep("org", "GET", "/organizer/events", "Мои мероприятия (администратору — все): статус, поиск, период", "O", "F24", "event, v_event_sales")
ep("org", "POST", "/organizer/events", "Создать мероприятие (черновик) с типами билетов и интересами", "O", "F25", "event, ticket_type, event_interest")
ep("org", "GET", "/organizer/events/{id}", "Мероприятие для редактирования", "O", "F25", "event, ticket_type")
ep("org", "PATCH", "/organizer/events/{id}", "Изменить мероприятие (с проверкой версии If-Match)", "O", "F25", "event, event_interest")
ep("org", "DELETE", "/organizer/events/{id}", "Переместить в корзину (мягкое удаление)", "O", "F24", "fn_soft_delete_event")
ep("org", "POST", "/organizer/events/{id}/publish", "Опубликовать: draft → published, уведомления подписчикам", "O", "F25", "event, fn_event_notify_subscribers")
ep("org", "POST", "/organizer/events/{id}/unpublish", "Снять с публикации: published → draft (нет активных заказов)", "O", "F24, F25", "event")
ep("org", "POST", "/organizer/events/{id}/cancel", "Отменить: возврат всех заказов и уведомления покупателей", "O", "F25", "event, fn_event_cancel_cascade")
ep("org", "GET", "/organizer/events/trash", "Корзина: срок до очистки", "O", "F27", "v_event_trash")
ep("org", "POST", "/organizer/events/{id}/restore", "Восстановить из корзины", "O", "F27", "fn_restore_event")
ep("org", "DELETE", "/organizer/events/{id}/purge", "Удалить навсегда (если нет заказов и отзывов)", "A", "F27", "event")
ep("org", "POST", "/organizer/events/{id}/ticket-types", "Добавить тип билета", "O", "F25", "ticket_type")
ep("org", "PATCH", "/organizer/ticket-types/{id}", "Изменить тип билета (количество нельзя сделать меньше проданного)", "O", "F25", "ticket_type")
ep("org", "DELETE", "/organizer/ticket-types/{id}", "Удалить тип билета без продаж", "O", "F25", "ticket_type")
ep("org", "GET", "/organizer/events/{id}/sales", "Продажи: выручка, проданные билеты, остатки по типам", "O", "F26", "v_event_sales")
ep("org", "GET", "/organizer/events/{id}/orders", "Оплаченные заказы мероприятия (данные покупателя маскируются)", "O", "F26", "v_order_summary")

# ---------------------------------------------------------------------------------------------------- справочники
ep("dic", "GET", "/catalogs/{name}", "Записи справочника (categories, interests, venues, cities) с числом ссылок", "O", "F30", "category, interest, venue, city")
ep("dic", "POST", "/catalogs/{name}", "Добавить запись (категории и города — только администратор)", "O", "F30", "category, interest, venue, city")
ep("dic", "PATCH", "/catalogs/{name}/{id}", "Изменить запись", "O", "F30", "category, interest, venue, city")
ep("dic", "DELETE", "/catalogs/{name}/{id}", "Удалить запись; при наличии ссылок — 409 с перечнем ссылок", "O", "F30", "ON DELETE RESTRICT")

# ---------------------------------------------------------------------------------------------------- импорт и экспорт
ep("io", "GET", "/templates", "Шаблоны импорта и экспорта (свои; администратору — все)", "O", "F41", "data_template")
ep("io", "POST", "/templates", "Создать шаблон: формат, кодировка, разделитель, сопоставление, расписание", "O", "F41, F28, F29", "data_template")
ep("io", "GET", "/templates/{id}", "Шаблон", "O", "F41", "data_template")
ep("io", "PUT", "/templates/{id}", "Изменить шаблон", "O", "F41", "data_template")
ep("io", "DELETE", "/templates/{id}", "Удалить шаблон", "O", "F41", "data_template")
ep("io", "POST", "/import/preview", "Загрузка файла: заголовки, первые строки, автосопоставление, проверка строк (без записи в БД)", "O", "F28", "—")
ep("io", "POST", "/import/jobs", "Запустить импорт: файл, сопоставление, режим ошибок (только корректные / всё или ничего)", "O", "F28", "import_job, event, venue")
ep("io", "GET", "/export/columns", "Доступные столбцы и связанные сущности для источника экспорта", "O", "F29", "data_dictionary")
ep("io", "POST", "/export/jobs", "Запустить экспорт: источник, фильтры, столбцы, формат, кодировка", "O", "F29", "import_job")
ep("io", "GET", "/jobs", "История задач импорта и экспорта", "O", "F28, F29", "import_job")
ep("io", "GET", "/jobs/{id}", "Состояние задачи: статус, прогресс, счётчики", "O", "F28, F29", "import_job")
ep("io", "POST", "/jobs/{id}/cancel", "Отменить задачу (откат незавершённой транзакции)", "O", "F28, F29", "import_job")
ep("io", "GET", "/jobs/{id}/report", "Отчёт об ошибках строк (CSV)", "O", "F28", "import_job.error_report")
ep("io", "GET", "/jobs/{id}/file", "Скачать файл результата экспорта", "O", "F29", "import_job")

# ---------------------------------------------------------------------------------------------------- администрирование
ep("adm", "GET", "/admin/dashboard", "Плитки, график запросов к API, состояние сервисов, последние действия", "A", "F33", "v_admin_dashboard, api_request_log, audit_log")
ep("adm", "GET", "/admin/users", "Пользователи: поиск, роль, статус, страницы", "A", "F34", "user_account")
ep("adm", "GET", "/admin/users/{id}", "Карточка: сведения, сессии, последние действия", "A", "F35", "user_account, user_session, audit_log")
ep("adm", "PATCH", "/admin/users/{id}", "Изменить данные пользователя", "A", "F35", "user_account")
ep("adm", "POST", "/admin/users/{id}/block", "Заблокировать: is_active = false, сессии завершаются", "A", "F34, F35", "user_account, user_session")
ep("adm", "POST", "/admin/users/{id}/unblock", "Разблокировать", "A", "F34, F35", "user_account")
ep("adm", "PUT", "/admin/users/{id}/role", "Сменить роль (себе нельзя)", "A", "F35", "user_account, user_role")
ep("adm", "POST", "/admin/users/{id}/reset-password", "Временный пароль (показывается один раз), требуется смена при входе", "A", "F35", "user_account")
ep("adm", "POST", "/admin/users/{id}/terminate-sessions", "Завершить все сессии пользователя", "A", "F35", "user_session")
ep("adm", "DELETE", "/admin/users/{id}", "Удалить учётную запись (мягкое удаление; себя нельзя)", "A", "F35", "user_account")
ep("adm", "POST", "/admin/users/{id}/restore", "Восстановить удалённую учётную запись", "A", "", "user_account")
ep("adm", "GET", "/admin/roles", "Роли и их права (JSON-разрешения)", "A", "", "user_role")
ep("adm", "PUT", "/admin/roles/{code}/permissions", "Изменить права роли (admin изменить нельзя)", "A", "", "user_role")
ep("adm", "GET", "/admin/api-sources", "Внешние источники: статус, ответ, RPS, TTL, последний запрос", "A", "F33, F36", "api_source")
ep("adm", "POST", "/admin/api-sources", "Добавить источник (ключ шифруется)", "A", "F36", "api_source")
ep("adm", "GET", "/admin/api-sources/{id}", "Настройки источника (ключ не возвращается)", "A", "F36", "api_source")
ep("adm", "PATCH", "/admin/api-sources/{id}", "Изменить URL, ключ, таймаут, повторы, RPS, TTL, автосинхронизацию, включение", "A", "F36", "api_source")
ep("adm", "POST", "/admin/api-sources/{id}/test", "Проверить подключение: код и время ответа", "A", "F36", "api_request_log")
ep("adm", "GET", "/admin/api-sources/{id}/requests", "Последние запросы источника", "A", "F36", "api_request_log")
ep("adm", "GET", "/admin/cache", "Записи кеша: источник, статус, размер, срок", "A", "F37", "api_cache")
ep("adm", "GET", "/admin/cache/stats", "Сводка: записей, объём, устарело, ошибки", "A", "F37", "v_api_cache_stats")
ep("adm", "POST", "/admin/cache/invalidate", "Инвалидировать выбранные записи или источник", "A", "F37", "api_cache")
ep("adm", "POST", "/admin/cache/clear", "Очистить кеш (источник или весь)", "A", "F37", "fn_purge_api_cache")
ep("adm", "POST", "/admin/cache/refresh", "Обновить кеш сейчас (запрос к внешнему API)", "A", "F37", "fn_api_cache_put")
ep("adm", "GET", "/admin/sync/status", "Плитки: последняя синхронизация, ожидают, конфликты, ошибки", "A", "F38", "sync_operation, api_source")
ep("adm", "GET", "/admin/sync/queue", "Очередь синхронизации всех пользователей", "A", "F38", "sync_operation")
ep("adm", "POST", "/admin/sync/run", "Запустить загрузку данных из внешних API (источник, режим)", "A", "F38", "api_source, api_request_log, event, venue")
ep("adm", "POST", "/admin/sync/operations/{id}/resolve", "Разрешить конфликт: server_wins или client_wins", "A", "F38", "sync_operation")
ep("adm", "POST", "/admin/sync/operations/{id}/retry", "Повторить операцию с ошибкой: failed → pending", "A", "F38", "sync_operation")
ep("adm", "POST", "/admin/sync/operations/{id}/discard", "Отбросить операцию с ошибкой: failed → discarded", "A", "F38", "sync_operation")
ep("adm", "GET", "/admin/audit", "Журнал аудита: пользователь, действие, сущность, период", "A", "F39", "v_audit_view")
ep("adm", "GET", "/admin/logs", "Журнал приложения: уровень, поиск, период, страницы", "A", "F40", "файлы журналов сервера")
ep("adm", "GET", "/admin/logs/download", "Выгрузка журналов (текущий и ротированные файлы)", "A", "F40", "файлы журналов сервера")
ep("adm", "PUT", "/admin/logs/level", "Изменить уровень журналирования без перезапуска", "A", "", "—")
ep("adm", "GET", "/admin/settings", "Параметры системы с границами значений", "A", "F42", "app_setting")
ep("adm", "PATCH", "/admin/settings", "Сохранить параметры (проверка границ, запись в аудит)", "A", "F42", "app_setting")
ep("adm", "POST", "/admin/settings/reset", "Вернуть значения по умолчанию", "A", "F42", "app_setting")
ep("adm", "POST", "/admin/maintenance/run", "Запустить служебный проход вручную", "A", "F33", "fn_run_maintenance")

# ---------------------------------------------------------------------------------------------------- синхронизация клиента
ep("sync", "POST", "/sync/push", "Отправить накопленные изменения; ответ — результат по каждой операции", "U", "F38", "sync_operation")
ep("sync", "GET", "/sync/pull", "Изменения сервера после метки времени (мои данные, справочники, афиша)", "U", "F38", "v_event_catalog, favorite, subscription")
ep("sync", "GET", "/sync/operations", "Статусы моих операций очереди, в том числе конфликты", "U", "F38", "sync_operation")

for i, e in enumerate(EP, 1):
    e["no"] = i

N_EP = len(EP)
N_BY_GROUP = {g: sum(1 for e in EP if e["group"] == g) for g in GROUPS}

ACCESS_TEXT = {"-": "без входа", "U": "вошедший пользователь", "O": "организатор (свои данные), администратор",
               "M": "модератор, администратор", "A": "администратор"}

# ---------------------------------------------------------------------------------------------------- матрица прав
# ● разрешено; ○ только свои данные; — запрещено. Столбцы: гость, пользователь, организатор, модератор, администратор
Y, OWN, N = "●", "○", "—"
RBAC = [
    ("Просмотр", [
        ("Афиша, карточки мероприятий, площадки, отзывы, погода", [Y, Y, Y, Y, Y]),
        ("Рекомендации, главная с персональной подборкой", [N, Y, Y, Y, Y]),
    ]),
    ("Личные функции", [
        ("Профиль, смена пароля, 2FA, сессии, интересы, интерфейс", [N, Y, Y, Y, Y]),
        ("Избранное, подписки, сохранённые фильтры, уведомления", [N, Y, Y, Y, Y]),
    ]),
    ("Покупки", [
        ("Создание заказа, оплата, отмена и возврат", [N, OWN, OWN, OWN, OWN]),
        ("Просмотр своих заказов и билетов", [N, OWN, OWN, OWN, OWN]),
        ("Отзыв и оценка мероприятия (после покупки)", [N, OWN, OWN, OWN, OWN]),
    ]),
    ("Мероприятия организатора", [
        ("Создание и изменение мероприятий, типов билетов", [N, N, OWN, N, Y]),
        ("Публикация, снятие с публикации, отмена мероприятия", [N, N, OWN, N, Y]),
        ("Мягкое удаление и восстановление из корзины", [N, N, OWN, N, Y]),
        ("Окончательное удаление из корзины", [N, N, N, N, Y]),
        ("Продажи мероприятия, заказы мероприятия", [N, N, OWN, N, Y]),
        ("Проход по билету (сканирование кода)", [N, N, OWN, N, Y]),
    ]),
    ("Справочники", [
        ("Интересы и площадки: добавление, изменение, удаление без ссылок", [N, N, Y, N, Y]),
        ("Категории и города: добавление, изменение, удаление без ссылок", [N, N, N, N, Y]),
        ("Геокодирование адреса площадки (Nominatim)", [N, N, Y, N, Y]),
    ]),
    ("Импорт и экспорт", [
        ("Импорт мероприятий (мастер, задачи)", [N, N, OWN, N, Y]),
        ("Экспорт своих данных (мероприятия, продажи, заказы мероприятий)", [N, N, OWN, N, Y]),
        ("Экспорт журнала аудита и пользователей", [N, N, N, N, Y]),
        ("Шаблоны импорта и экспорта", [N, N, OWN, N, Y]),
    ]),
    ("Модерация", [
        ("Очередь отзывов, решение «одобрить / отклонить»", [N, N, N, Y, Y]),
    ]),
    ("Администрирование", [
        ("Дашборд, пользователи, блокировка, роль, сброс пароля, сессии", [N, N, N, N, Y]),
        ("Права ролей", [N, N, N, N, Y]),
        ("Внешние API: настройка, проверка, синхронизация", [N, N, N, N, Y]),
        ("Кеш API: просмотр, инвалидация, очистка, обновление", [N, N, N, N, Y]),
        ("Очередь синхронизации и разрешение конфликтов", [N, N, N, N, Y]),
        ("Журнал аудита, журналы приложения", [N, N, N, N, Y]),
        ("Настройки системы, служебный проход", [N, N, N, N, Y]),
    ]),
]

# ---------------------------------------------------------------------------------------------------- параметры списков
QUERY_PARAMS = [
    ("page, page_size", "Номер страницы (с 1) и размер страницы (по умолчанию default_page_size, не более 100)", "все списки"),
    ("sort", "Список полей через запятую; «-» перед именем — по убыванию: sort=start_at,-rating_avg", "все списки"),
    ("q", "Текстовый поиск: полнотекстовый (tsvector, русская конфигурация) и по триграммам (опечатки)", "/events, /venues, /admin/users"),
    ("category_id, interest_id, city_id, venue_id, organizer_id", "Фильтры по справочникам (допускается список через запятую)", "/events"),
    ("date_from, date_to", "Период начала мероприятия (ISO 8601, включительно)", "/events, /orders, /admin/audit"),
    ("price_min, price_max, age_max, has_tickets", "Цена билета, возрастное ограничение, «только с билетами»", "/events"),
    ("status", "Статус сущности (event_status, order_status, review_status и т. п.)", "/organizer/events, /orders, /moderation/reviews"),
    ("fields", "Список возвращаемых полей (сокращает ответ)", "списки"),
]

# ---------------------------------------------------------------------------------------------------- примеры запросов
EXAMPLES = [
    ("POST /auth/login", "Вход администратора: пароль верен, нужна 2FA",
     '{ "login": "admin", "password": "Admin#2026" }',
     '{ "two_factor_required": true, "challenge_token": "eyJhbGciOi…", "expires_in": 300 }'),
    ("POST /auth/2fa/verify", "Подтверждение кодом TOTP",
     '{ "challenge_token": "eyJhbGciOi…", "code": "492817" }',
     '{ "access_token": "eyJhbGciOi…", "refresh_token": "u9X…", "token_type": "bearer", "expires_in": 900,\n'
     '  "user": { "id": 5, "login": "admin", "role": "admin" } }'),
    ("POST /orders", "Создание заказа: билеты одного мероприятия",
     '{ "items": [ { "ticket_type_id": 14, "quantity": 2 }, { "ticket_type_id": 15, "quantity": 1 } ] }',
     '{ "id": 31, "order_number": "A11-000031", "status": "new", "total_amount": "4500.00",\n'
     '  "expires_at": "2026-10-31T21:15:00+03:00", "items": [ … ] }'),
    ("POST /orders/{id}/pay", "Оплата заказа через шлюз-заглушку",
     '{ "method": "card", "gateway_token": "tok_test_ok" }',
     '{ "id": 31, "status": "paid", "tickets": [ { "id": 77, "ticket_code": "3F9A0C1B7D22E4A8" }, … ] }'),
    ("POST /orders (ошибка)", "Не хватает билетов",
     '{ "items": [ { "ticket_type_id": 14, "quantity": 9 } ] }',
     '{ "type": "https://afisha11.local/errors/UA001", "title": "Недостаточно билетов", "status": 409, "code": "UA001",\n'
     '  "detail": "Недостаточно билетов «Стандарт»: осталось 4", "request_id": "5d0c…" }'),
    ("POST /import/jobs", "Запуск импорта (multipart/form-data: file + options)",
     'options = { "format": "csv", "encoding": "utf-8", "delimiter": ";", "mode": "valid_only",\n'
     '            "mapping": { "Название": "title", "Начало": "start_at", "Площадка": "venue_id" } }',
     '{ "id": 12, "status": "queued", "progress_percent": 0, "rows_total": 0 }'),
    ("POST /sync/push", "Отправка офлайн-очереди (идемпотентность по client_uuid)",
     '{ "device_id": "WS-ARTUR-01", "operations": [\n'
     '  { "client_uuid": "6b1f…", "entity_type": "favorite", "operation": "insert", "payload": { "event_id": 8 },\n'
     '    "client_updated_at": "2026-10-31T20:41:10+03:00" } ] }',
     '{ "results": [ { "client_uuid": "6b1f…", "status": "applied", "entity_id": 40 } ] }'),
]

if __name__ == "__main__":
    print(N_EP, N_BY_GROUP)
