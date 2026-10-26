# -*- coding: utf-8 -*-
"""
Локализация оболочки (меню, шапка, общие кнопки): RU по умолчанию, EN по переключателю в профиле.
Ключ — русская строка; tr("Афиша") вернёт "Events" при lang == "en". Неизвестные строки не меняются,
так что содержимое экранов остаётся на русском (по ТЗ переводится только оболочка).
"""

LANG = {"code": "ru"}

EN = {
    # меню и группы
    "Афиша": "Events", "Мои билеты": "My tickets", "Организатор": "Organizer", "Модерация": "Moderation",
    "Администрирование": "Administration",
    "Главная": "Home", "Каталог мероприятий": "Catalog", "Площадки": "Venues", "Рекомендации": "For you",
    "Избранное": "Favorites", "Подписки": "Subscriptions", "Мои заказы": "My orders",
    "Мои отзывы и оценки": "My reviews", "Уведомления": "Notifications", "Профиль и настройки": "Profile and settings",
    "Мои мероприятия": "My events", "Корзина мероприятий": "Trash", "Мастер импорта": "Import wizard",
    "Мастер экспорта": "Export wizard", "Справочники": "Catalogs", "Шаблоны импорта и экспорта": "Import/export templates",
    "Модерация отзывов": "Review moderation", "Дашборд": "Dashboard", "Пользователи": "Users",
    "Внешние API": "External APIs", "Кеш API": "API cache", "Синхронизация": "Synchronization",
    "Журнал аудита": "Audit log", "Журналы приложения": "App logs", "Настройки системы": "System settings",
    "Карточка мероприятия": "Event", "Площадка": "Venue", "Оформление заказа": "Checkout", "Оплата": "Payment",
    "Заказ оплачен": "Order paid", "Заказ": "Order", "Билет": "Ticket", "Отзыв и оценка": "Review",
    "Редактор мероприятия": "Event editor", "Продажи по мероприятию": "Event sales", "Проверка отзыва": "Review check",
    "Карточка пользователя": "User card", "Вход": "Sign in", "Регистрация": "Sign up", "Смена пароля": "Change password",
    "Код подтверждения (2FA)": "Verification code (2FA)", "Нет доступа": "Access denied", "Не найдено": "Not found",
    "Ошибка сервера": "Server error",
    # шапка и общие действия
    "Поиск мероприятий…": "Search events…", "Выйти": "Sign out", "Войти": "Sign in", "Профиль": "Profile",
    "Гость": "Guest", "Пользователь": "User", "Администратор": "Administrator",
    "Офлайн": "Offline", "Онлайн": "Online", "Симулировать офлайн": "Simulate offline",
    "Повторить": "Retry", "Отмена": "Cancel", "Сохранить": "Save", "Закрыть": "Close", "Назад": "Back", "Далее": "Next",
    "Нет связи с сервером. Изменения сохраняются в очередь": "No connection. Changes are queued",
    "Тема": "Theme", "Справка": "Help", "Горячие клавиши": "Hotkeys",
    "Прототип": "Prototype", "синхронизация": "last sync", "в очереди": "queued", "данные от": "data as of",
    "Применить": "Apply", "Сбросить": "Reset", "Удалить": "Delete", "Создать": "Create", "Изменить": "Edit",
    "Экспорт": "Export", "Импорт": "Import", "Найти": "Search", "Да": "Yes", "Нет": "No",
}

ROLE_RU = {"guest": "Гость", "user": "Пользователь", "organizer": "Организатор",
           "moderator": "Модератор", "admin": "Администратор"}
ROLE_EN = {"guest": "Guest", "user": "User", "organizer": "Organizer", "moderator": "Moderator", "admin": "Administrator"}


def set_lang(code):
    LANG["code"] = code


def tr(text):
    """Перевод строки оболочки."""
    if LANG["code"] == "en":
        return EN.get(text, text)
    return text


def role_name(role):
    return (ROLE_EN if LANG["code"] == "en" else ROLE_RU).get(role, role)
