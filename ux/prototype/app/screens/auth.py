# -*- coding: utf-8 -*-
"""F01 Вход · F02 Регистрация · F03 Код подтверждения (2FA) · F04 Смена пароля"""
import re
from datetime import datetime, timedelta

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QLineEdit, QSizePolicy

from .. import mock
from ..registry import page
from ..screen import Screen
from ..widgets.basic import (STRETCH, Field, StrengthBar, btn, card, col, line_edit, lbl, note, password_strength, row)

DEMO = [("Пользователь", "artur"), ("Организатор", "elena"), ("Модератор", "maxim"), ("Админ", "admin")]
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


def center(card_widget, title, subtitle=""):
    """Заголовок бренда над карточкой формы."""
    return col(lbl("АФИША 11", "brand", align=Qt.AlignCenter), lbl(title, "h2", align=Qt.AlignCenter),
               lbl(subtitle, "muted", wrap=True, align=Qt.AlignCenter) if subtitle else None, 8, card_widget, spacing=4)


def go_after_login(screen):
    """Куда вести после успешного входа: сохранённый маршрут, обязательная смена пароля или главная."""
    s = screen.s
    if s.user.get("must_change_password"):
        return screen.go("password_change", forced=True)
    if s.return_to:
        rid, params = s.return_to
        s.return_to = None
        return screen.go(rid, **params)
    return screen.go("home")


@page("login")
class LoginScreen(Screen):
    auth_screen = True

    def build(self):
        self.outer.setContentsMargins(24, 36, 24, 24)
        self.login_edit = line_edit("Логин или e-mail")
        self.login_edit.setObjectName("login_edit")
        self.pass_edit = line_edit("Пароль", password=True)
        self.pass_edit.setObjectName("pass_edit")
        f_login = Field("Логин", self.login_edit, rule=lambda: "" if self.login_edit.text().strip() else "Введите логин")
        f_pass = Field("Пароль", self.pass_edit, rule=lambda: "" if self.pass_edit.text() else "Введите пароль")
        self.f_login, self.f_pass = f_login, f_pass
        self.err = lbl("", "error", wrap=True)
        self.err.setVisible(False)
        self.err.setObjectName("login_error")
        self.submit = btn("Войти", on=self.on_submit)
        self.submit.setMinimumHeight(38)
        self.submit.setObjectName("btn_login")
        self.submit.setDefault(True)
        self.pass_edit.returnPressed.connect(self.on_submit)
        self.login_edit.returnPressed.connect(self.on_submit)
        reg = btn("Регистрация", "accent", on=lambda: self.go("register"))
        reg.setObjectName("btn_register")
        guest = btn("Войти как гость", "secondary", on=self.on_guest)
        guest.setObjectName("btn_guest")
        msg = ""
        if self.params.get("reason") == "need_login":
            msg = "Чтобы продолжить, войдите в аккаунт."
        form = card(f_login, f_pass, self.err, self.submit, row(reg, STRETCH, guest), spacing=12, margins=24)
        demo = None
        if not getattr(self.ctx, "live", False):
            demo_chips = [btn(name, "chip", on=lambda lg=lg: self.fill(lg)) for name, lg in DEMO]
            demo = card(lbl("Демо-доступ", "h3"),
                        lbl("Нажмите роль, чтобы подставить учётную запись. Пароль: «Логин#2026», например Artur#2026.", "small", wrap=True),
                        row(*demo_chips, STRETCH, spacing=6), spacing=8, margins=16)
        top = center(form, "Вход в систему", msg or "Афиша мероприятий, билеты и рекомендации")
        self.outer.addWidget(top)
        if demo is not None:
            self.outer.addWidget(demo)
        self.outer.addStretch(1)
        self.bind("login.submit", self.submit)
        self.bind("login.submit_2fa", self.submit)
        self.bind("login.fail", self.submit)
        self.bind("login.register", reg)
        self.bind("login.guest", guest)

    def fill(self, login):
        self.login_edit.setText(login)
        self.pass_edit.setText(login.capitalize() + "#2026")
        self.err.setVisible(False)

    def show_error(self, text):
        self.err.setText(text)
        self.err.setVisible(True)

    def on_guest(self):
        self.s.login_guest()
        self.go("home")

    def on_submit(self):
        ok1, ok2 = self.f_login.check(), self.f_pass.check()
        if not (ok1 and ok2):
            return
        self.attempt(self.login_edit.text().strip(), self.pass_edit.text())

    def attempt(self, login, password):
        s, db = self.s, self.db
        now = datetime.now()
        if s.blocked_until and s.blocked_until > now:
            left = max(1, int((s.blocked_until - now).total_seconds() // 60) + 1)
            self.show_error(f"Слишком много неудачных попыток. Вход заблокирован, повторите через {left} мин.")
            return
        if self.ctx.session.offline:
            self.show_error("Нет связи с сервером. Вход возможен только при подключении к сети.")
            return
        user = db.user_by_login(login) or next((u for u in db.users if u["email"].lower() == login.lower()), None)
        if not user or not db.check_password(user["login"], password):
            s.failed_attempts += 1
            left = db.settings["max_attempts"] - s.failed_attempts
            db.log("WARNING", f"auth: неудачный вход «{login}» ({s.failed_attempts})")
            if left <= 0:
                s.blocked_until = now + timedelta(minutes=db.settings["lockout_min"])
                s.failed_attempts = 0
                self.show_error(f"Слишком много неудачных попыток. Вход заблокирован на {db.settings['lockout_min']} минут.")
            else:
                self.show_error(f"Неверный логин или пароль. Осталось попыток: {left}.")
            self.pass_edit.setProperty("invalid", True)
            self.pass_edit.style().unpolish(self.pass_edit)
            self.pass_edit.style().polish(self.pass_edit)
            return
        if user["status"] == "blocked":
            self.show_error("Учётная запись заблокирована администратором. Обратитесь в поддержку.")
            return
        if user["twofa"]:
            s.pending_user = user
            self.go("two_factor")
            return
        s.login(user)
        self.ctx.ok(f"Добро пожаловать, {user['full_name'].split()[0]}!")
        go_after_login(self)


@page("register")
class RegisterScreen(Screen):
    auth_screen = True

    def build(self):
        self.outer.setContentsMargins(24, 28, 24, 24)
        self.e_login = line_edit("Латиница, цифры, _")
        self.e_email = line_edit("name@example.com")
        self.e_name = line_edit("Имя и фамилия")
        self.e_city = QComboBox()
        cities = [] if getattr(self.ctx, "live", False) else mock.CITIES
        if getattr(self.ctx, "live", False):
            self.e_city.addItem("Не указан", None)
        for cid, name in cities:
            self.e_city.addItem(name, cid)
        self.e_pw = line_edit("Не короче 8 символов", password=True)
        self.e_pw2 = line_edit("Повторите пароль", password=True)
        self.strength = StrengthBar()
        self.e_pw.textChanged.connect(self.strength.set_password)
        agree_text = "Я принимаю условия использования и политику обработки персональных данных"
        self.agree = QCheckBox()
        self.agree.setAccessibleName(agree_text)
        self.agree_text = lbl(agree_text, None, wrap=True)
        self.agree_text.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        # Click on the complete, wrapped text toggles the same accessible checkbox.
        self.agree_text.mouseReleaseEvent = lambda event: self.agree.toggle() if event.button() == Qt.LeftButton else None
        agree_row = row(self.agree, (self.agree_text, 1), spacing=8, align=Qt.AlignTop)
        self.f_login = Field("Логин *", self.e_login, "3–20 символов: латинские буквы, цифры, подчёркивание",
                             rule=lambda: self._rule_login())
        self.f_email = Field("E-mail *", self.e_email, rule=lambda: "" if EMAIL_RE.match(self.e_email.text().strip()) else "Введите корректный e-mail")
        self.f_name = Field("Имя и фамилия *", self.e_name,
                            rule=lambda: "" if len(self.e_name.text().split()) >= 2 else "Укажите имя и фамилию")
        self.f_pw = Field("Пароль *", self.e_pw, "Минимум 8 символов, заглавные и строчные буквы, цифра", rule=lambda: self._rule_pw())
        self.f_pw2 = Field("Повтор пароля *", self.e_pw2,
                           rule=lambda: "" if self.e_pw2.text() == self.e_pw.text() and self.e_pw2.text() else "Пароли не совпадают")
        self.err = lbl("", "error", wrap=True)
        self.err.setVisible(False)
        self.submit = btn("Создать аккаунт", on=self.on_submit)
        self.submit.setMinimumHeight(38)
        self.submit.setObjectName("btn_create")
        to_login = btn("Уже есть аккаунт? Войти", "link", on=lambda: self.go("login"))
        to_login.setObjectName("btn_to_login")
        form = card(self.f_login, self.f_email, self.f_name, Field("Город", self.e_city),
                    self.f_pw, self.strength, self.f_pw2, agree_row, self.err, self.submit, row(STRETCH, to_login, STRETCH),
                    spacing=10, margins=24)
        self.outer.addWidget(col(lbl("АФИША 11", "brand", align=Qt.AlignCenter),
                                 lbl("Создание аккаунта", "h2", align=Qt.AlignCenter), 8, form, spacing=4))
        self.outer.addStretch(1)
        self.bind("register.submit", self.submit)
        self.bind("register.to_login", to_login)

    def _rule_login(self):
        v = self.e_login.text().strip()
        if len(v) < 3 or len(v) > 20:
            return "Логин — от 3 до 20 символов"
        if not re.fullmatch(r"[A-Za-z0-9_]+", v):
            return "Допустимы латинские буквы, цифры и подчёркивание"
        return ""

    def _rule_pw(self):
        pw = self.e_pw.text()
        if len(pw) < 8:
            return "Пароль короче 8 символов"
        if password_strength(pw)[0] < 3:
            return "Добавьте заглавные и строчные буквы и цифру"
        return ""

    def on_submit(self):
        oks = [f.check() for f in (self.f_login, self.f_email, self.f_name, self.f_pw, self.f_pw2)]
        if not self.agree.isChecked():
            self.err.setText("Подтвердите согласие с условиями использования.")
            self.err.setVisible(True)
            oks.append(False)
        else:
            self.err.setVisible(False)
        if not all(oks):
            return
        try:      # «серверная» проверка: дубликаты логина и e-mail
            u = self.db.register_user(self.e_login.text().strip(), self.e_email.text().strip(), self.e_name.text().strip(),
                                      self.e_city.currentData(), self.e_pw.text())
        except mock.MockError as ex:
            (self.f_login if "логин" in str(ex) else self.f_email).set_error(str(ex))
            return
        self.s.login(u)
        self.ctx.ok(f"Добро пожаловать, {u['full_name'].split()[0]}! Аккаунт создан.")
        self.go("home")


@page("two_factor")
class TwoFactorScreen(Screen):
    auth_screen = True

    def build(self):
        self.outer.setContentsMargins(24, 60, 24, 24)
        u = (self.s.pending_user or {"login": ""}) if getattr(self.ctx, "live", False) else (self.s.pending_user or self.db.user_by_login("admin"))
        self.pending = u
        self.code = QLineEdit()
        self.code.setMaxLength(6)
        self.code.setAlignment(Qt.AlignCenter)
        self.code.setPlaceholderText("••••••")
        self.code.setStyleSheet("font-size: 26px; letter-spacing: 10px; padding: 8px;")
        self.code.setObjectName("code_edit")
        self.code.returnPressed.connect(self.on_submit)
        self.f_code = Field("", self.code, rule=lambda: "" if len(self.code.text()) == 6 and self.code.text().isdigit() else "Введите 6 цифр")
        self.err = lbl("", "error", wrap=True, align=Qt.AlignCenter)
        self.err.setVisible(False)
        self.submit = btn("Подтвердить", on=self.on_submit)
        self.submit.setMinimumHeight(38)
        back = btn("Назад", "link", on=lambda: (self.s.__setattr__("pending_user", None), self.go("login")))
        back.setObjectName("btn_back")
        live = getattr(self.ctx, "live", False)
        description = "Для входа нужен второй фактор." if live else f"Для входа как «{u['login']}» нужен второй фактор."
        hint = "Введите одноразовый код из приложения-аутентификатора." if live else "Демо-код: 123456. В боевой версии — одноразовый код TOTP из приложения-аутентификатора."
        form = card(lbl(description, "muted", wrap=True, align=Qt.AlignCenter),
                    self.f_code, self.err, self.submit,
                    lbl(hint, "small", wrap=True, align=Qt.AlignCenter),
                    row(STRETCH, back, STRETCH), spacing=12, margins=24)
        self.outer.addWidget(col(lbl("АФИША 11", "brand", align=Qt.AlignCenter),
                                 lbl("Код подтверждения", "h2", align=Qt.AlignCenter), 8, form, spacing=4))
        self.outer.addStretch(1)
        self.bind("two_factor.ok", self.submit)
        self.bind("two_factor.ok_admin", self.submit)
        self.bind("two_factor.back", back)

    def on_submit(self):
        if not self.f_code.check():
            return
        if self.code.text() != "123456":
            self.err.setText("Неверный код. Проверьте время на устройстве и попробуйте снова.")
            self.err.setVisible(True)
            self.db.log("WARNING", f"auth: неверный код 2FA для {self.pending['login']}")
            return
        u = self.pending
        self.s.login(u)
        self.ctx.ok("Вход выполнен. Двухфакторная проверка пройдена.")
        if u["role"] == "admin":
            self.go("admin_dashboard")
        else:
            go_after_login(self)


@page("password_change")
class PasswordChangeScreen(Screen):
    auth_screen = True

    def build(self):
        self.outer.setContentsMargins(24, 40, 24, 24)
        forced = bool(self.params.get("forced") or (self.s.user or {}).get("must_change_password"))
        self.forced = forced
        self.cur = line_edit("Текущий пароль", password=True)
        self.new = line_edit("Новый пароль", password=True)
        self.rep = line_edit("Повторите новый пароль", password=True)
        self.strength = StrengthBar()
        self.new.textChanged.connect(self.strength.set_password)
        self.f_cur = Field("Текущий пароль", self.cur, rule=lambda: "" if self.cur.text() else "Введите текущий пароль")
        self.f_new = Field("Новый пароль", self.new, "Минимум 8 символов, заглавные и строчные буквы, цифра",
                           rule=lambda: "" if password_strength(self.new.text())[0] >= 3 and len(self.new.text()) >= 8
                           else "Пароль слишком простой")
        self.f_rep = Field("Повтор пароля", self.rep, rule=lambda: "" if self.rep.text() == self.new.text() and self.rep.text() else "Пароли не совпадают")
        save = btn("Сохранить пароль", on=self.on_save)
        save.setMinimumHeight(38)
        save.setObjectName("btn_save_password")
        cancel = btn("Отмена", "secondary", on=lambda: self.go("profile"))
        cancel.setObjectName("btn_cancel")
        cancel.setVisible(not forced)
        items = []
        if forced:
            items.append(note("Администратор сбросил ваш пароль. Задайте новый, чтобы продолжить работу.", "warning"))
        if not forced or getattr(self.ctx, "live", False):
            # Контракт POST /auth/password требует текущий пароль и при сбросе.
            items.append(self.f_cur)
        items += [self.f_new, self.strength, self.f_rep, row(save, cancel, STRETCH)]
        form = card(*items, spacing=10, margins=24)
        self.outer.addWidget(col(lbl("АФИША 11", "brand", align=Qt.AlignCenter),
                                 lbl("Смена пароля", "h2", align=Qt.AlignCenter), 8, form, spacing=4))
        self.outer.addStretch(1)
        self.bind("password_change.save", save)
        self.bind("password_change.cancel", cancel)

    def on_save(self):
        fields = [self.f_new, self.f_rep] + ([] if self.forced else [self.f_cur])
        if not all([f.check() for f in fields]):
            return
        u = self.s.user
        if not self.forced and not self.db.check_password(u["login"], self.cur.text()):
            self.f_cur.set_error("Текущий пароль указан неверно")
            return
        self.db.passwords[u["login"]] = self.new.text()
        u["must_change_password"] = False
        self.db.audit_add(u["login"], "UPDATE", "user", u["id"], "password_hash=…", "password_hash=… (Argon2id)")
        self.ctx.ok("Пароль изменён. Остальные сессии завершены.")
        self.go("home")
