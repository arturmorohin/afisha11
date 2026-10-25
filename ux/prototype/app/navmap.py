# -*- coding: utf-8 -*-
"""
Единый источник правды по навигации приложения «Афиша 11».
Из этих данных строятся: PySide6-прототип (router), диаграмма переходов,
таблицы в документе UX и приложение к ТЗ.

Роли: guest (без входа), user, organizer, moderator, admin.
Права наследуются так: organizer и moderator включают права user; admin включает все.
"""

ROLES = [
    ("guest", "Гость", "Просмотр афиши без входа; для покупки и избранного нужна авторизация"),
    ("user", "Пользователь", "Покупка билетов, избранное, подписки, отзывы, рекомендации"),
    ("organizer", "Организатор", "Права пользователя + управление своими мероприятиями, импорт и экспорт"),
    ("moderator", "Модератор", "Права пользователя + модерация отзывов"),
    ("admin", "Администратор", "Все права + управление пользователями, API, кешем, аудитом и настройками"),
]

G, U, O, M, A = "guest", "user", "organizer", "moderator", "admin"
ALL = {G, U, O, M, A}
AUTH = {U, O, M, A}            # любой вошедший
ORG = {O, A}
MOD = {M, A}
ADM = {A}

# id, заголовок, роли, родитель (для хлебных крошек), группа меню (None = не в меню), тип экрана
# kind: page – страница в основной оболочке; auth – полноэкранная форма без меню;
#       dialog – модальное окно; wizard – пошаговый мастер; error – служебный экран
ROUTES = [
    # --- авторизация (полноэкранные формы)
    dict(id="login", title="Вход", roles={G}, parent=None, menu=None, kind="auth", code="F01"),
    dict(id="register", title="Регистрация", roles={G}, parent="login", menu=None, kind="auth", code="F02"),
    dict(id="two_factor", title="Код подтверждения (2FA)", roles={G}, parent="login", menu=None, kind="auth", code="F03"),
    dict(id="password_change", title="Смена пароля", roles=AUTH, parent=None, menu=None, kind="auth", code="F04"),

    # --- афиша
    dict(id="home", title="Главная", roles=ALL, parent=None, menu="Афиша", kind="page", code="F05"),
    dict(id="events", title="Каталог мероприятий", roles=ALL, parent="home", menu="Афиша", kind="page", code="F06"),
    dict(id="event_details", title="Карточка мероприятия", roles=ALL, parent="events", menu=None, kind="page", code="F07"),
    dict(id="venues", title="Площадки", roles=ALL, parent="home", menu="Афиша", kind="page", code="F08"),
    dict(id="venue_details", title="Площадка", roles=ALL, parent="venues", menu=None, kind="page", code="F09"),
    dict(id="recommendations", title="Рекомендации", roles=AUTH, parent="home", menu="Афиша", kind="page", code="F10"),
    dict(id="favorites", title="Избранное", roles=AUTH, parent="home", menu="Афиша", kind="page", code="F11"),
    dict(id="subscriptions", title="Подписки", roles=AUTH, parent="home", menu="Афиша", kind="page", code="F12"),

    # --- покупка билетов
    dict(id="checkout", title="Оформление заказа", roles=AUTH, parent="event_details", menu=None, kind="page", code="F13"),
    dict(id="payment", title="Оплата", roles=AUTH, parent="checkout", menu=None, kind="page", code="F14"),
    dict(id="order_done", title="Заказ оплачен", roles=AUTH, parent="my_orders", menu=None, kind="page", code="F15"),
    dict(id="my_orders", title="Мои заказы", roles=AUTH, parent="home", menu="Мои билеты", kind="page", code="F16"),
    dict(id="order_details", title="Заказ", roles=AUTH, parent="my_orders", menu=None, kind="page", code="F17"),
    dict(id="my_tickets", title="Мои билеты", roles=AUTH, parent="home", menu="Мои билеты", kind="page", code="F18"),
    dict(id="ticket_view", title="Билет", roles=AUTH, parent="my_tickets", menu=None, kind="dialog", code="F19"),

    # --- рейтинг и отзывы
    dict(id="my_reviews", title="Мои отзывы и оценки", roles=AUTH, parent="home", menu="Мои билеты", kind="page", code="F20"),
    dict(id="review_edit", title="Отзыв и оценка", roles=AUTH, parent="event_details", menu=None, kind="dialog", code="F21"),

    # --- личное
    dict(id="notifications", title="Уведомления", roles=AUTH, parent="home", menu="Мои билеты", kind="page", code="F22"),
    dict(id="profile", title="Профиль и настройки", roles=AUTH, parent="home", menu="__bottom__", kind="page", code="F23"),

    # --- организатор
    dict(id="org_events", title="Мои мероприятия", roles=ORG, parent="home", menu="Организатор", kind="page", code="F24"),
    dict(id="event_editor", title="Редактор мероприятия", roles=ORG, parent="org_events", menu=None, kind="page", code="F25"),
    dict(id="event_sales", title="Продажи по мероприятию", roles=ORG, parent="org_events", menu=None, kind="page", code="F26"),
    dict(id="event_trash", title="Корзина мероприятий", roles=ORG, parent="org_events", menu="Организатор", kind="page", code="F27"),
    dict(id="import_wizard", title="Мастер импорта", roles=ORG, parent="org_events", menu="Организатор", kind="wizard", code="F28"),
    dict(id="export_wizard", title="Мастер экспорта", roles=ORG, parent="org_events", menu="Организатор", kind="wizard", code="F29"),
    dict(id="catalogs", title="Справочники", roles=ORG, parent="org_events", menu="Организатор", kind="page", code="F30"),

    # --- модерация
    dict(id="moderation", title="Модерация отзывов", roles=MOD, parent="home", menu="Модерация", kind="page", code="F31"),
    dict(id="moderation_review", title="Проверка отзыва", roles=MOD, parent="moderation", menu=None, kind="dialog", code="F32"),

    # --- администрирование
    dict(id="admin_dashboard", title="Дашборд", roles=ADM, parent="home", menu="Администрирование", kind="page", code="F33"),
    dict(id="admin_users", title="Пользователи", roles=ADM, parent="admin_dashboard", menu="Администрирование", kind="page", code="F34"),
    dict(id="admin_user_card", title="Карточка пользователя", roles=ADM, parent="admin_users", menu=None, kind="page", code="F35"),
    dict(id="admin_api", title="Внешние API", roles=ADM, parent="admin_dashboard", menu="Администрирование", kind="page", code="F36"),
    dict(id="admin_cache", title="Кеш API", roles=ADM, parent="admin_dashboard", menu="Администрирование", kind="page", code="F37"),
    dict(id="admin_sync", title="Синхронизация", roles=ADM, parent="admin_dashboard", menu="Администрирование", kind="page", code="F38"),
    dict(id="admin_audit", title="Журнал аудита", roles=ADM, parent="admin_dashboard", menu="Администрирование", kind="page", code="F39"),
    dict(id="admin_logs", title="Журналы приложения", roles=ADM, parent="admin_dashboard", menu="Администрирование", kind="page", code="F40"),
    dict(id="templates", title="Шаблоны импорта и экспорта", short="Шаблоны", roles=ORG, parent="org_events", menu="Организатор", kind="page", code="F41"),
    dict(id="admin_settings", title="Настройки системы", roles=ADM, parent="admin_dashboard", menu="Администрирование", kind="page", code="F42"),

    # --- служебные
    dict(id="error_403", title="Нет доступа", roles=ALL, parent=None, menu=None, kind="error", code="E403"),
    dict(id="error_404", title="Не найдено", roles=ALL, parent=None, menu=None, kind="error", code="E404"),
    dict(id="error_500", title="Ошибка сервера", roles=ALL, parent=None, menu=None, kind="error", code="E500"),
]

ROUTE_IDS = {r["id"] for r in ROUTES}

MENU_ORDER = ["Афиша", "Мои билеты", "Организатор", "Модерация", "Администрирование"]

# (id, откуда, действие пользователя, куда, условие/примечание); id используется в коде экранов и в проверке навигации
# Специальные цели: BACK – предыдущий экран, GUARD_LOGIN – перенаправление на вход с возвратом,
# DIALOG:<name> – модальное окно без смены маршрута, EXIT – завершение работы.
TRANSITIONS = [
    # ---- вход и регистрация
    ("login.submit", "login", "Кнопка «Войти», данные верны", "home", "роль user / guest; если must_change_password – сначала password_change"),
    ("login.submit_2fa", "login", "Кнопка «Войти», данные верны, роль admin или включена 2FA", "two_factor", "пароль принят, нужен второй фактор"),
    ("login.register", "login", "Ссылка «Регистрация»", "register", ""),
    ("login.guest", "login", "Кнопка «Войти как гость»", "home", "роль guest, без обращения к серверу"),
    ("login.fail", "login", "Неверный пароль / сервер недоступен", "login", "сообщение об ошибке под полем; после 5 попыток блокировка на 15 мин"),
    ("two_factor.ok", "two_factor", "Верный код, роль user / organizer / moderator", "home", ""),
    ("two_factor.ok_admin", "two_factor", "Верный код, роль admin", "admin_dashboard", "вход в административную панель только после 2FA"),
    ("two_factor.back", "two_factor", "Ссылка «Назад»", "login", ""),
    ("register.submit", "register", "Кнопка «Создать аккаунт», данные верны", "home", "автоматический вход с ролью user, toast «Добро пожаловать»"),
    ("register.to_login", "register", "Ссылка «Уже есть аккаунт»", "login", ""),
    ("password_change.save", "password_change", "Кнопка «Сохранить пароль»", "home", "после обязательной смены (сброс администратором)"),
    ("password_change.cancel", "password_change", "Кнопка «Отмена»", "profile", "если смена добровольная"),

    # ---- главная и каталог
    ("home.category", "home", "Плитка категории / «Все мероприятия»", "events", "фильтр категории подставляется автоматически"),
    ("home.event", "home", "Карточка мероприятия в подборке", "event_details", ""),
    ("home.recommendations", "home", "Блок «Рекомендуем вам», ссылка «Все рекомендации»", "recommendations", "для guest – предложение войти"),
    ("home.venues", "home", "Пункт меню «Площадки»", "venues", ""),
    ("home.search", "home", "Строка глобального поиска (Ctrl+F)", "events", "запрос переносится в поле поиска каталога"),
    ("events.open", "events", "Клик по карточке или Enter", "event_details", ""),
    ("events.favorite", "events", "Кнопка «♥» на карточке", "events", "guest: перенаправление на вход (GUARD_LOGIN); user: toast «Добавлено в избранное», остаёмся на экране"),
    ("events.save_filter", "events", "Кнопка «Сохранить фильтр»", "DIALOG:save_filter", ""),
    ("events.venue", "events", "Ссылка на площадку в карточке", "venue_details", ""),
    ("event_details.buy", "event_details", "Кнопка «Купить билеты»", "checkout", "guest: GUARD_LOGIN; событие не published или распродано: кнопка неактивна"),
    ("event_details.review", "event_details", "Кнопка «Оставить отзыв»", "review_edit", "доступна, если куплен билет и событие началось"),
    ("event_details.venue", "event_details", "Ссылка на площадку", "venue_details", ""),
    ("event_details.favorite", "event_details", "Кнопка «♥ В избранное»", "event_details", "guest: GUARD_LOGIN; user: toast, остаёмся на экране"),
    ("event_details.subscribe", "event_details", "Кнопка «Подписаться»", "DIALOG:add_subscription", "guest: GUARD_LOGIN; выбор организатора / категории / интереса, после добавления toast со ссылкой «Открыть подписки»"),
    ("event_details.breadcrumb", "event_details", "Хлебная крошка «Каталог» / Alt+←", "events", ""),
    ("venues.open", "venues", "Клик по строке", "venue_details", ""),
    ("venue_details.event", "venue_details", "Карточка мероприятия на площадке", "event_details", ""),
    ("venue_details.subscribe", "venue_details", "Кнопка «Подписаться на площадку»", "DIALOG:add_subscription", "guest: GUARD_LOGIN; площадка подставляется автоматически"),

    # ---- рекомендации, избранное, подписки
    ("recommendations.open", "recommendations", "Карточка рекомендации", "event_details", "блок «Почему рекомендуем»"),
    ("recommendations.dismiss", "recommendations", "Кнопка «Не интересно»", "recommendations", "рекомендация скрывается, toast с отменой"),
    ("recommendations.interests", "recommendations", "Кнопка «Настроить интересы»", "profile", "открывается вкладка «Интересы»"),
    ("favorites.open", "favorites", "Клик по карточке", "event_details", ""),
    ("favorites.remove", "favorites", "Кнопка «Убрать»", "favorites", "toast «Удалено из избранного» с кнопкой «Отменить»"),
    ("favorites.catalog", "favorites", "Кнопка «К каталогу» (список пуст)", "events", ""),
    ("subscriptions.add", "subscriptions", "Кнопка «Добавить подписку»", "DIALOG:add_subscription", "выбор: категория / интерес / площадка / организатор"),
    ("subscriptions.toggle", "subscriptions", "Переключатель «Активна»", "subscriptions", "сохраняется сразу"),
    ("subscriptions.target", "subscriptions", "Ссылка на объект подписки", "events", "каталог открывается с применённым фильтром"),
    ("subscriptions.delete", "subscriptions", "Кнопка «Удалить»", "subscriptions", "после подтверждения; toast с кнопкой «Отменить»"),

    # ---- покупка билетов
    ("checkout.pay", "checkout", "Кнопка «Перейти к оплате»", "payment", "создаётся заказ new, резерв на 15 минут (fn_create_order)"),
    ("checkout.no_stock", "checkout", "Недостаточно билетов", "checkout", "ошибка у позиции, остаток показывается"),
    ("checkout.cancel", "checkout", "Кнопка «Отмена»", "event_details", ""),
    ("payment.pay", "payment", "Кнопка «Оплатить»", "order_done", "заказ → paid, выпускаются билеты (fn_pay_order)"),
    ("payment.fail", "payment", "Банк отклонил платёж (тестовая карта 4000 0000 0000 0002)", "payment", "заказ остаётся new до конца резерва, ошибка под формой"),
    ("payment.expired", "payment", "Таймер резерва истёк", "my_orders", "заказ → cancelled, toast «Время резерва истекло»"),
    ("payment.cancel", "payment", "Кнопка «Отменить заказ»", "my_orders", "заказ → cancelled, остаток билетов возвращается"),
    ("order_done.tickets", "order_done", "Кнопка «Показать билеты»", "my_tickets", ""),
    ("order_done.orders", "order_done", "Кнопка «К моим заказам»", "my_orders", ""),
    ("my_orders.open", "my_orders", "Клик по заказу", "order_details", ""),
    ("my_orders.filter", "my_orders", "Фильтр статуса / дат", "my_orders", "сохраняемый фильтр"),
    ("my_orders.catalog", "my_orders", "Кнопка «К каталогу» (заказов нет)", "events", ""),
    ("my_orders.pay", "my_orders", "Кнопка «Оплатить» у заказа new", "payment", ""),
    ("order_details.pay", "order_details", "Кнопка «Оплатить» у заказа new", "payment", "резерв ещё действует"),
    ("order_details.cancel", "order_details", "Кнопка «Отменить заказ» (статус new)", "my_orders", "после подтверждения; билеты возвращаются в продажу"),
    ("order_details.refund", "order_details", "Кнопка «Вернуть билеты»", "my_orders", "paid → refunded, если до начала более 24 часов (подтверждение в диалоге)"),
    ("order_details.event", "order_details", "Ссылка на мероприятие", "event_details", ""),
    ("order_details.tickets", "order_details", "Кнопка «Билеты»", "my_tickets", ""),
    ("my_tickets.show_code", "my_tickets", "Кнопка «Показать код»", "ticket_view", "QR / код билета"),
    ("my_tickets.event", "my_tickets", "Ссылка на мероприятие", "event_details", ""),
    ("ticket_view.close", "ticket_view", "Кнопка «Закрыть» / Esc", "BACK", ""),

    # ---- отзывы
    ("my_reviews.edit", "my_reviews", "Кнопка «Изменить»", "review_edit", "отзыв снова уходит на модерацию"),
    ("my_reviews.event", "my_reviews", "Ссылка на мероприятие", "event_details", ""),
    ("my_reviews.rate", "my_reviews", "Кнопка «Оценить» у посещённого мероприятия", "review_edit", ""),
    ("review_edit.submit", "review_edit", "Кнопка «Отправить на модерацию»", "BACK", "review.status = pending, toast"),
    ("review_edit.cancel", "review_edit", "Кнопка «Отмена»", "BACK", "подтверждение при несохранённом тексте"),

    # ---- уведомления и профиль
    ("notifications.new_event", "notifications", "Клик по уведомлению о новом мероприятии", "event_details", "уведомление помечается прочитанным"),
    ("notifications.order", "notifications", "Клик по уведомлению о заказе", "order_details", ""),
    ("notifications.review", "notifications", "Клик по уведомлению об отзыве", "my_reviews", ""),
    ("notifications.settings", "notifications", "Кнопка «Настроить типы»", "profile", "вкладка «Уведомления»"),
    ("profile.password", "profile", "Вкладка «Безопасность» → «Сменить пароль»", "password_change", ""),
    ("profile.logout", "profile", "Кнопка «Выйти»", "login", "завершение сессии, очистка токена"),
    ("profile.save", "profile", "Кнопка «Сохранить» (Ctrl+S)", "profile", "toast «Изменения сохранены»"),

    # ---- организатор
    ("org_events.create", "org_events", "Кнопка «Создать» (Ctrl+N)", "event_editor", "режим создания, статус draft"),
    ("org_events.edit", "org_events", "Двойной клик по строке / «Изменить»", "event_editor", ""),
    ("org_events.sales", "org_events", "Кнопка «Продажи»", "event_sales", ""),
    ("org_events.trash", "org_events", "Ссылка «Корзина (N)»", "event_trash", ""),
    ("org_events.delete", "org_events", "Кнопка «Удалить»", "org_events", "мягкое удаление после подтверждения; toast с «Отменить»; запись появляется в корзине"),
    ("org_events.import", "org_events", "Кнопка «Импорт» (Ctrl+I)", "import_wizard", ""),
    ("org_events.export", "org_events", "Кнопка «Экспорт» (Ctrl+E)", "export_wizard", "учитываются текущие фильтры"),
    ("event_editor.save", "event_editor", "Кнопка «Сохранить» (Ctrl+S)", "event_editor", "двусторонняя валидация, toast"),
    ("event_editor.publish", "event_editor", "Кнопка «Опубликовать»", "org_events", "draft → published, рассылка уведомлений подписчикам"),
    ("event_editor.cancel_event", "event_editor", "Кнопка «Отменить мероприятие»", "org_events", "published → cancelled, заказы возвращаются"),
    ("event_editor.sales", "event_editor", "Кнопка «Продажи»", "event_sales", "только для сохранённых мероприятий"),
    ("event_editor.close", "event_editor", "Кнопка «Закрыть»", "org_events", "диалог «Сохранить изменения?» при правках"),
    ("event_sales.export", "event_sales", "Кнопка «Экспорт отчёта»", "export_wizard", ""),
    ("event_sales.event", "event_sales", "Кнопка «К мероприятию»", "event_editor", ""),
    ("event_trash.restore", "event_trash", "Кнопка «Восстановить»", "org_events", "deleted_at = NULL, toast"),
    ("event_trash.purge", "event_trash", "Кнопка «Удалить навсегда»", "event_trash", "только администратор; подтверждение"),
    ("import_wizard.templates", "import_wizard", "Ссылка «Управление шаблонами»", "templates", "шаблон сопоставления колонок можно сохранить на шаге 2"),
    ("export_wizard.templates", "export_wizard", "Ссылка «Управление шаблонами»", "templates", ""),
    ("import_wizard.finish", "import_wizard", "Шаг 4 «Готово»", "org_events", "итоговый отчёт об ошибках можно сохранить"),
    ("import_wizard.cancel", "import_wizard", "Кнопка «Отмена» на любом шаге", "org_events", "транзакция откатывается"),
    ("export_wizard.finish", "export_wizard", "Шаг 3 «Готово»", "org_events", "файл сохранён, toast с путём"),
    ("export_wizard.cancel", "export_wizard", "Кнопка «Отмена» на шагах 1–2", "org_events", "файл не создаётся"),
    ("export_wizard.finish_audit", "export_wizard", "Шаг 3 «Готово» (выгрузка журнала аудита)", "admin_audit", "возврат туда, откуда открыт мастер"),
    ("export_wizard.cancel_audit", "export_wizard", "Кнопка «Отмена» (выгрузка журнала аудита)", "admin_audit", ""),
    ("catalogs.crud", "catalogs", "Вкладки «Категории / Интересы / Площадки / Города»", "catalogs", "CRUD в таблице + форма-диалог"),

    # ---- модерация
    ("moderation.open", "moderation", "Клик по отзыву", "moderation_review", ""),
    ("moderation_review.approve", "moderation_review", "Кнопка «Одобрить»", "moderation", "pending → approved, пересчёт рейтинга"),
    ("moderation_review.reject", "moderation_review", "Кнопка «Отклонить» (обязательна причина)", "moderation", "pending → rejected, уведомление автору"),

    # ---- администрирование
    ("admin_dashboard.users", "admin_dashboard", "Плитка «Пользователи»", "admin_users", ""),
    ("admin_dashboard.api_errors", "admin_dashboard", "Плитка «Ошибки API»", "admin_api", ""),
    ("admin_dashboard.reviews", "admin_dashboard", "Плитка «Отзывы на проверке»", "moderation", ""),
    ("admin_dashboard.cache", "admin_dashboard", "Плитка «Кеш»", "admin_cache", ""),
    ("admin_dashboard.audit", "admin_dashboard", "Плитка «Журнал аудита»", "admin_audit", ""),
    ("admin_users.open", "admin_users", "Клик по строке", "admin_user_card", ""),
    ("admin_user_card.reset_password", "admin_user_card", "Кнопка «Сбросить пароль»", "admin_user_card", "must_change_password = true; временный пароль показывается один раз"),
    ("admin_user_card.end_sessions", "admin_user_card", "Кнопка «Завершить сессии»", "admin_user_card", "revoked_at проставляется во всех user_session"),
    ("admin_user_card.block", "admin_user_card", "Кнопка «Заблокировать» / «Разблокировать»", "admin_user_card", ""),
    ("admin_user_card.role", "admin_user_card", "Кнопка «Сменить роль»", "admin_user_card", "после подтверждения; запись в журнале аудита"),
    ("admin_user_card.delete", "admin_user_card", "Кнопка «Удалить»", "admin_users", "мягкое удаление после подтверждения"),
    ("admin_api.save", "admin_api", "Кнопка «Сохранить» (Ctrl+S)", "admin_api", "таймаут, повторы, лимит запросов, TTL, ключ; ключ шифруется"),
    ("admin_api.test", "admin_api", "Кнопка «Проверить подключение»", "admin_api", "результат и время ответа в toast"),
    ("admin_api.sync", "admin_api", "Кнопка «Синхронизировать сейчас»", "admin_sync", ""),
    ("admin_api.cache", "admin_api", "Ссылка «Открыть кеш источника»", "admin_cache", ""),
    ("admin_cache.invalidate", "admin_cache", "Кнопка «Инвалидировать выбранные»", "admin_cache", ""),
    ("admin_cache.clear", "admin_cache", "Кнопка «Очистить кеш»", "admin_cache", "после подтверждения"),
    ("admin_sync.run", "admin_sync", "Кнопка «Запустить синхронизацию» (Ctrl+Shift+S)", "admin_sync", "прогресс-бар, журнал запросов"),
    ("admin_sync.resolve", "admin_sync", "Конфликт в очереди → «Разрешить»", "admin_sync", "server_wins / client_wins"),
    ("admin_audit.export", "admin_audit", "Кнопка «Экспорт журнала»", "export_wizard", "сущность audit_log"),
    ("admin_logs.filter", "admin_logs", "Фильтр уровня / поиск", "admin_logs", ""),
    ("templates.create", "templates", "Кнопка «Создать шаблон»", "DIALOG:template_edit", "имя, тип, кодировка, разделитель, сопоставление колонок, расписание автоэкспорта"),
    ("templates.edit", "templates", "Кнопка «Изменить» / двойной клик по строке", "DIALOG:template_edit", "то же окно с заполненными полями"),
    ("templates.use", "templates", "Кнопка «В мастер» у шаблона импорта", "import_wizard", "шаблон подставляется на шаге 2"),
    ("templates.use_export", "templates", "Кнопка «В мастер» у шаблона экспорта", "export_wizard", "формат, кодировка и разделитель подставляются на шаге 2"),
    ("admin_settings.save", "admin_settings", "Кнопка «Сохранить» (Ctrl+S)", "admin_settings", ""),

    # ---- служебные
    ("error_403.home", "error_403", "Кнопка «На главную»", "home", ""),
    ("error_404.home", "error_404", "Кнопка «На главную»", "home", ""),
    ("error_500.retry", "error_500", "Кнопка «Повторить»", "BACK", "повторяет последний запрос"),
    ("error_500.offline", "error_500", "Кнопка «Работать офлайн»", "home", "включается офлайн-режим, данные из локальной копии"),
]

TRANSITION_IDS = {t[0] for t in TRANSITIONS}


# Глобальные переходы: доступны из любого экрана оболочки
GLOBAL_TRANSITIONS = [
    ("Боковое меню", "любой пункт меню своей роли", "соответствующий маршрут"),
    ("Колокольчик в шапке", "клик", "notifications"),
    ("Меню пользователя → Профиль", "клик", "profile"),
    ("Меню пользователя → Выйти", "клик", "login"),
    ("Alt+← / Alt+→", "история переходов", "BACK / FORWARD"),
    ("Хлебные крошки", "клик по предку", "родительский маршрут"),
    ("Нет прав на маршрут", "автоматически", "error_403 (guest – login с возвратом)"),
    ("Объект не найден", "автоматически", "error_404"),
    ("Сервер вернул 5xx", "автоматически", "error_500"),
]

# (сочетание, действие, область, настраиваемое)
HOTKEYS = [
    ("Ctrl+F", "Поиск: фокус в строку поиска", "все списки", "да"),
    ("Ctrl+S", "Сохранить форму", "формы, профиль, настройки", "да"),
    ("Ctrl+N", "Создать запись", "списки с CRUD", "да"),
    ("Ctrl+I", "Открыть мастер импорта", "организатор, администратор", "да"),
    ("Ctrl+E", "Открыть мастер экспорта", "организатор, администратор", "да"),
    ("F5", "Обновить данные экрана", "все экраны", "да"),
    ("Ctrl+Shift+R", "Обновить / инвалидировать кеш API", "администратор", "да"),
    ("Ctrl+Shift+S", "Запустить синхронизацию с API", "администратор", "да"),
    ("Alt+←  /  Alt+→", "Назад / вперёд по истории", "все экраны", "нет"),
    ("Ctrl+,", "Открыть профиль и настройки", "вошедшие пользователи", "нет"),
    ("F1", "Справка по горячим клавишам", "все экраны", "нет"),
    ("Esc", "Закрыть диалог / отменить действие", "диалоги, мастера", "нет"),
]

# Ключевые сценарии (последовательности маршрутов)
SCENARIOS = [
    ("Покупка билетов", "user",
     ["login", "home", "events", "event_details", "checkout", "payment", "order_done", "my_tickets"]),
    ("Рекомендации и подписка", "user",
     ["profile", "recommendations", "event_details", "subscriptions", "notifications"]),
    ("Отзыв и рейтинг", "user",
     ["my_orders", "order_details", "event_details", "review_edit", "my_reviews"]),
    ("Публикация мероприятия и импорт", "organizer",
     ["org_events", "import_wizard", "org_events", "event_editor", "event_sales"]),
    ("Модерация отзыва", "moderator",
     ["moderation", "moderation_review"]),
    ("Администрирование внешнего API", "admin",
     ["two_factor", "admin_dashboard", "admin_api", "admin_sync", "admin_cache", "admin_audit"]),
]


def route(rid):
    for r in ROUTES:
        if r["id"] == rid:
            return r
    raise KeyError(rid)


def allowed(role, rid):
    return role in route(rid)["roles"]


if __name__ == "__main__":
    ids = {r["id"] for r in ROUTES}
    bad = []
    assert len({t[0] for t in TRANSITIONS}) == len(TRANSITIONS), "дубликаты id переходов"
    for _id, a, _, b, _ in TRANSITIONS:
        if a not in ids:
            bad.append(a)
        if b not in ids and not b.startswith("DIALOG:") and b != "BACK":
            bad.append(b)
    for r in ROUTES:
        if r["parent"] and r["parent"] not in ids:
            bad.append(r["parent"])
    for _, _, seq in SCENARIOS:
        for s in seq:
            if s not in ids:
                bad.append(s)
    print("routes:", len(ROUTES), "transitions:", len(TRANSITIONS), "bad:", bad)
    # каждый маршрут достижим
    targets = {t[3] for t in TRANSITIONS}
    glob = {"notifications", "profile", "login", "error_403", "error_404", "error_500"}
    print("no inbound:", [i for i in ids if i not in targets and i not in glob])
