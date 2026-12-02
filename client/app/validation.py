"""Клиентская проверка не заменяет серверную."""
import re

LOGIN = re.compile(r'^[a-zA-Z0-9_]{3,20}$')
EMAIL = re.compile(r'^[^\s@]+@[^\s@]+\.[^\s@]+$')


def password_error(value):
    if len(value) < 8:
        return 'Пароль короче 8 символов'
    if len(value) > 128:
        return 'Пароль длиннее 128 символов'
    if not (re.search(r'[a-zа-яё]', value) and re.search(r'[A-ZА-ЯЁ]', value) and re.search(r'[0-9]', value)):
        return 'Добавьте заглавные и строчные буквы и цифру'
    return ''


def register_errors(data):
    errors = {}
    if not LOGIN.fullmatch(data.get('login', '')):
        errors['login'] = 'Логин: 3–20 символов, латиница, цифры и подчёркивание'
    email = data.get('email', '').strip()
    if len(email) > 100 or not EMAIL.fullmatch(email):
        errors['email'] = 'Укажите корректный e-mail'
    name = ' '.join(data.get('full_name', '').split())
    if len(name) < 3 or len(name) > 150 or len(name.split(' ')) < 2:
        errors['full_name'] = 'Укажите имя и фамилию (до 150 символов)'
    problem = password_error(data.get('password', ''))
    if problem:
        errors['password'] = problem
    return errors
