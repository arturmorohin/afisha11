"""Живые адаптеры представлений UX-прототипа.

Классы наследуют реальные Screen-классы прототипа; build повторяет их структуру,
но подключает обработчики Window. Ни MockDB, ни маршрутизатор прототипа в
рабочем пути не используются. API/сессия принадлежат контроллеру.
"""
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QWidget

from ux.prototype.app.screens.auth import LoginScreen, RegisterScreen, TwoFactorScreen, PasswordChangeScreen, center
from ux.prototype.app.widgets.basic import STRETCH, Field, StrengthBar, card, col, lbl, note, row


def live_context(controller):
    # Screen.__init__ сохраняет эти ссылки; адаптированные build никогда не
    # вызывают методы db/router прототипа. Вся логика идёт в настоящий Window.
    return SimpleNamespace(controller=controller, session=controller, db=None, router=None)


def centered(screen):
    """Как MainWindow.on_navigated в prototype/shell.py: auth до 560 px."""
    screen.setMaximumWidth(560)
    wrapper = QWidget(); lay = QHBoxLayout(wrapper); lay.setContentsMargins(0, 0, 0, 0)
    lay.addStretch(1); lay.addWidget(screen, 1000); lay.addStretch(1)
    return wrapper


def api_field(title, widget, feedback, hint=''):
    """Field из прототипа и отдельная строка реальной серверной ошибки."""
    field = Field(title, widget, hint)
    field.layout().addWidget(feedback)
    return field


class LiveLoginScreen(LoginScreen):
    """Адаптация LoginScreen.build: убрать только demo и подключить API."""
    def __init__(self, controller):
        super().__init__(live_context(controller))

    def build(self):
        from .window import button, edit, label
        c = self.ctx.controller
        self.outer.setContentsMargins(24, 36, 24, 24)
        c.login_name = edit('login'); c.login_name.setPlaceholderText('Логин или e-mail')
        c.login_password = edit('password', True); c.login_password.setPlaceholderText('Пароль')
        c.login_name_error = label('', 'error'); c.login_password_error = label('', 'error')
        f_login = api_field('Логин', c.login_name, c.login_name_error)
        f_pass = api_field('Пароль', c.login_password, c.login_password_error)
        submit = button('Войти', c.submit_login); submit.setMinimumHeight(38); submit.setObjectName('btn_login')
        c.login_name.returnPressed.connect(c.submit_login); c.login_password.returnPressed.connect(c.submit_login)
        reg = button('Регистрация', c.show_register, 'accent'); reg.setObjectName('btn_register')
        guest = button('Войти как гость', c.show_catalog, 'secondary'); guest.setObjectName('btn_guest')
        form = card(f_login, f_pass, submit, row(reg, STRETCH, guest), spacing=12, margins=24)
        self.outer.addWidget(center(form, 'Вход в систему', 'Афиша мероприятий, билеты и рекомендации'))
        self.outer.addStretch(1)
        self.bind('login.submit', submit); self.bind('login.register', reg); self.bind('login.guest', guest)


class LiveRegisterScreen(RegisterScreen):
    """RegisterScreen.build: реальные поля и обработчик вместо MockDB."""
    def __init__(self, controller):
        super().__init__(live_context(controller))

    def build(self):
        from .window import button, edit, label
        c = self.ctx.controller
        self.outer.setContentsMargins(24, 28, 24, 24)
        c.reg_inputs = {}; fields = []
        for name, caption, secret, hint in [
            ('login', 'Логин *', False, '3–20 символов: латинские буквы, цифры, подчёркивание'),
            ('email', 'E-mail *', False, ''), ('full_name', 'Имя и фамилия *', False, ''),
            ('password', 'Пароль *', True, 'Минимум 8 символов, заглавные и строчные буквы, цифра')]:
            field = edit('register_' + name, secret); error = label('', 'error')
            c.reg_inputs[name] = (field, error); fields.append(api_field(caption, field, error, hint))
        c.reg_password = c.reg_inputs['password'][0]
        strength = StrengthBar(); c.reg_password.textChanged.connect(strength.set_password)
        submit = button('Создать аккаунт', c.submit_register); submit.setMinimumHeight(38); submit.setObjectName('btn_create')
        to_login = button('Уже есть аккаунт? Войти', c.show_login, 'link'); to_login.setObjectName('btn_to_login')
        form = card(*fields, strength, submit, row(STRETCH, to_login, STRETCH), spacing=10, margins=24)
        self.outer.addWidget(col(lbl('АФИША 11', 'brand', align=Qt.AlignCenter),
                                 lbl('Создание аккаунта', 'h2', align=Qt.AlignCenter), 8, form, spacing=4))
        self.outer.addStretch(1)
        self.bind('register.submit', submit); self.bind('register.to_login', to_login)


class LiveTwoFactorScreen(TwoFactorScreen):
    """TwoFactorScreen.build: настоящий TOTP вместо демо-кода и mock user."""
    def __init__(self, controller):
        super().__init__(live_context(controller))

    def build(self):
        from .window import button, edit, label
        c = self.ctx.controller
        self.outer.setContentsMargins(24, 60, 24, 24)
        c.code_input = edit('totp_code'); c.code_input.setMaxLength(6)
        c.code_input.setAlignment(Qt.AlignCenter); c.code_input.setPlaceholderText('••••••')
        c.code_input.setStyleSheet('font-size: 26px; letter-spacing: 10px; padding: 8px;')
        c.code_input.returnPressed.connect(c.submit_code)
        c.code_error = label('', 'error')
        submit = button('Подтвердить', c.submit_code); submit.setMinimumHeight(38)
        back = button('Назад', c.show_login, 'link'); back.setObjectName('btn_back')
        form = card(lbl('Для входа нужен второй фактор.', 'muted', wrap=True, align=Qt.AlignCenter),
                    api_field('', c.code_input, c.code_error), submit,
                    lbl('Введите одноразовый код из приложения-аутентификатора.', 'small', wrap=True, align=Qt.AlignCenter),
                    row(STRETCH, back, STRETCH), spacing=12, margins=24)
        self.outer.addWidget(col(lbl('АФИША 11', 'brand', align=Qt.AlignCenter),
                                 lbl('Код подтверждения', 'h2', align=Qt.AlignCenter), 8, form, spacing=4))
        self.outer.addStretch(1); self.bind('two_factor.ok', submit); self.bind('two_factor.back', back)


class LivePasswordChangeScreen(PasswordChangeScreen):
    """PasswordChangeScreen.build: требования реального POST /auth/password."""
    def __init__(self, controller):
        super().__init__(live_context(controller))

    def build(self):
        from .window import button, edit, label
        c = self.ctx.controller
        self.outer.setContentsMargins(24, 40, 24, 24)
        c.current_password = edit('current_password', True); c.new_password = edit('new_password', True)
        c.current_password_error = label('', 'error'); c.new_password_error = label('', 'error')
        current = api_field('Текущий пароль', c.current_password, c.current_password_error)
        new = api_field('Новый пароль', c.new_password, c.new_password_error,
                        'Минимум 8 символов, заглавные и строчные буквы, цифра')
        strength = StrengthBar(); c.new_password.textChanged.connect(strength.set_password)
        save = button('Сохранить пароль', c.submit_password); save.setMinimumHeight(38); save.setObjectName('btn_save_password')
        form = card(note('Для продолжения необходимо сменить временный пароль.', 'warning'),
                    current, new, strength, row(save, STRETCH), spacing=10, margins=24)
        self.outer.addWidget(col(lbl('АФИША 11', 'brand', align=Qt.AlignCenter),
                                 lbl('Смена пароля', 'h2', align=Qt.AlignCenter), 8, form, spacing=4))
        self.outer.addStretch(1); self.bind('password_change.save', save)
