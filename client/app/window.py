"""Доступная оболочка и первые экраны реального API (без демо-подмены)."""
from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication, QImage, QImageReader, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
                               QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ux.prototype.app import theme
from ux.prototype.app.widgets.basic import ClickableFrame, Poster, card, col, line_edit, empty_state
from .api import ApiClient, Problem, Vault, server_url
from .config import ConfigStore
from .operations import Operations
from .media import external_https, fetch_poster, map_tile, map_url
from .formatting import moment, price, event_detail_sections, event_detail_fields, ticket_details, ticket_rows, ticket_stock, review_details, reviews_summary, weather_details, pagination_text
from .validation import password_error, register_errors
from .worker import start


class FeedbackLabel(QLabel):
    """Строка ошибки не оставляет пустое место, когда ошибки нет."""
    def setText(self, text):
        super().setText(text)
        self.setVisible(bool(text))

    def clear(self):
        self.setText('')


def label(text, role=None):
    w = FeedbackLabel(text) if role == 'error' else QLabel(text)
    if role == 'error': w.setVisible(bool(text))
    w.setWordWrap(True)
    w.setTextFormat(Qt.PlainText)
    w.setTextInteractionFlags(Qt.TextSelectableByMouse)
    if role: w.setProperty('role', role)
    return w


def edit(name, password=False):
    w = line_edit(password=password)
    w.setObjectName(name)
    names = {
        'server_url': 'Адрес сервера', 'login': 'Логин или e-mail', 'password': 'Пароль',
        'register_login': 'Регистрация: логин', 'register_email': 'Регистрация: e-mail',
        'register_full_name': 'Регистрация: имя и фамилия', 'register_password': 'Регистрация: пароль',
        'register_confirm': 'Регистрация: повтор пароля', 'confirm_password': 'Повтор нового пароля',
        'totp_code': 'Код двухфакторной проверки', 'setup_code': 'Код подключения двухфакторной проверки',
        'current_password': 'Текущий пароль', 'new_password': 'Новый пароль', 'search': 'Поиск мероприятий',
        'date_from': 'Дата с, год месяц день', 'date_to': 'Дата по, год месяц день',
        'price_min': 'Цена от', 'price_max': 'Цена до', 'age_max': 'Возраст до',
        'saved_filter_name': 'Название фильтра',
    }
    w.setAccessibleName(names.get(name, name))
    if password: w.setEchoMode(QLineEdit.Password)
    return w


def button(text, callback, variant=None):
    w = QPushButton(text)
    if variant: w.setProperty('variant', variant)
    w.clicked.connect(callback)
    return w


def auth_page(title, subtitle, form):
    """Композиция auth F01–F04: бренд и карточка по центру, без бокового меню."""
    page = QWidget(); outer = QVBoxLayout(page); outer.setContentsMargins(0, 10, 0, 24)
    container = QWidget(); container.setMaximumWidth(560)
    body = QVBoxLayout(container); body.setContentsMargins(0, 0, 0, 0); body.setSpacing(6)
    for text, role in (('АФИША 11', 'brand'), (title, 'h2'), (subtitle, 'muted')):
        if text:
            caption = label(text, role); caption.setAlignment(Qt.AlignCenter); body.addWidget(caption)
    body.addSpacing(8); body.addWidget(form)
    line = QHBoxLayout(); line.addStretch(1); line.addWidget(container, 1000); line.addStretch(1)
    outer.addLayout(line); outer.addStretch(1)
    return page


def form_field(title, field, error=None, hint=''):
    """Вертикальные поля как в прототипе, без фиксированной высоты текста."""
    parts = [label(title, 'small'), field]
    if hint: parts.append(label(hint, 'small'))
    if error: parts.append(error)
    return col(*parts, spacing=4)


class EventCard(ClickableFrame):
    """F06: виджет прототипа, содержимое только из API; высота зависит от текста."""
    def __init__(self, event, zone, open_event):
        super().__init__()
        from datetime import datetime
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        title = str(event.get('title') or 'Без названия')
        self.setObjectName('event_' + str(event['id']))
        self.setAccessibleName('Открыть мероприятие: ' + title)
        self.setProperty('card', 'true'); self.setProperty('hoverCard', 'true')
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum); policy.setHeightForWidth(True)
        self.setSizePolicy(policy); self.setMinimumWidth(0)
        layout = QVBoxLayout(self); layout.setContentsMargins(10, 10, 10, 12); layout.setSpacing(6)
        date = None
        if event.get('start_at') and zone:
            try:
                date = datetime.fromisoformat(event['start_at'].replace('Z', '+00:00'))
                if date.tzinfo is None: date = None
                else: date = date.astimezone(ZoneInfo(zone))
            except (TypeError, ValueError, ZoneInfoNotFoundError): date = None
        layout.addWidget(Poster(title, event.get('category_id'), str(event.get('category_name') or ''), date, h=124))
        self.title_label = label(title, 'h3'); self.title_label.setObjectName('event_card_title')
        title_policy = self.title_label.sizePolicy(); title_policy.setHorizontalPolicy(QSizePolicy.Ignored)
        title_policy.setHeightForWidth(True); self.title_label.setSizePolicy(title_policy)
        layout.addWidget(self.title_label)
        layout.addWidget(label(str(event.get('venue_name') or event.get('city_name') or 'Площадка не указана'), 'muted'))
        layout.addWidget(label(moment(event.get('start_at'), zone), 'small'))
        rating = event.get('rating_avg')
        layout.addWidget(label('★ ' + str(rating) if rating is not None else 'Пока нет оценок', 'small'))
        layout.addWidget(label(price(event.get('price_min'), event.get('price_max')), 'price'))
        stock = event.get('tickets_available')
        if type(stock) is int and stock >= 0:
            layout.addWidget(label(f'Доступно: {stock} (с учётом резерва)', 'small'))
        # Дочерние подписи/постер не перехватывают щелчок по карточке.
        for child in self.findChildren(QWidget): child.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.clicked.connect(lambda: open_event(event['id']))

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        height = self.layout().totalHeightForWidth(max(1, width))
        return max(self.layout().minimumSize().height(), height if height >= 0 else self.layout().sizeHint().height())


class PosterLabel(QLabel):
    """Изображение масштабируется в логических единицах Qt без растяжения."""
    def __init__(self):
        super().__init__()
        self.image = None
        self.setWordWrap(True)
        self.setMinimumWidth(0); self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setAccessibleName('Афиша мероприятия')
        self.setObjectName('event_poster')

    def clear_image(self, text):
        self.image = None
        self.clear()
        self.setText(text)
        self.setAccessibleDescription(text)

    def set_image(self, image):
        self.image = image
        self.setAccessibleDescription(self.accessibleName() + ' загружена')
        self.rescale()

    def rescale(self):
        if self.image is not None:
            self.setPixmap(QPixmap.fromImage(self.image).scaled(max(1, self.width()), 320,
                           Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.rescale()


class PageStack(QStackedWidget):
    """Размер только текущей страницы; скрытые формы не растягивают прокрутку."""
    def hasHeightForWidth(self):
        widget = self.currentWidget()
        return bool(widget and widget.hasHeightForWidth())

    def heightForWidth(self, width):
        widget = self.currentWidget()
        return widget.heightForWidth(width) if widget and widget.hasHeightForWidth() else -1

    def sizeHint(self):
        widget = self.currentWidget()
        return widget.sizeHint() if widget else super().sizeHint()

    def minimumSizeHint(self):
        widget = self.currentWidget()
        return widget.minimumSizeHint() if widget else super().minimumSizeHint()


class Window(QMainWindow):
    def __init__(self, server='', ca_bundle=True, config_store=None, vault_namespace=None, geometry_settings=None, no_save_settings=False):
        super().__init__()
        self.setWindowTitle('Афиша 11')
        self.setMinimumSize(1024, 768)
        self.resize(1280, 800)
        self.geometry_settings = geometry_settings
        self.api = None
        self.vault_namespace = vault_namespace
        self.acceptance_url = server_url(server) if vault_namespace else None
        if no_save_settings and (not server or ca_bundle is True or not ca_bundle):
            raise ValueError('Режим без сохранения требует адрес и явный CA')
        self.no_save_settings = no_save_settings
        self.config = None if no_save_settings else (config_store or ConfigStore())
        self.operations = Operations()
        self.config_warning = ('Режим без сохранения: адрес сервера из настроек не читается и не сохраняется.'
                               if no_save_settings else '')
        self.ca_bundle = ca_bundle
        self.tasks = set()
        self.catalog_task = None
        self.detail_task = None
        self.related_task = None
        self.review_task = None
        self.review_page = 1
        self.review_pages = 0
        self.review_zone = None
        self.weather_task = None
        self.poster_task = None
        self.map_task = None
        self.map_tile_data = None
        self.poster_url = None
        self.event_map_url = None
        self.event_source_url = None
        self.saved_filters_task = None
        self.current_event_id = None
        self.dictionaries = {}
        self.page = 1
        self.table_sort = []
        self.results_current = False
        self.pages = 1
        self.challenge = ''
        self.pending_setup = False
        self.restricted = ''
        self.setObjectName('mainWindow')
        # Используется реальная оболочка прототипа; только её контекст и маршруты живые.
        from ux.prototype.app.shell import MainWindow as PrototypeShell
        from .live_shell import context
        self.shell_context = context(self)
        self.shell = PrototypeShell(self.shell_context, persist=False)
        self.shell.setWindowFlags(Qt.Widget)
        self.shell.setMinimumSize(0, 0)  # ограничения рабочей области задаёт внешнее окно
        self.setCentralWidget(self.shell)
        self.side, self.topbar = self.shell.sidebar, self.shell.topbar
        self.shell_stack = self.shell.stack
        self.storage_notice = FeedbackLabel(''); self.storage_notice.setProperty('role', 'muted')
        self.storage_notice.setObjectName('storage_notice'); self.storage_notice.hide()
        self.notice = FeedbackLabel(''); self.notice.setProperty('role', 'muted')
        self.notice.setObjectName('notice'); self.notice.hide()
        self.shell.centralWidget().layout().insertWidget(0, self.storage_notice)
        self.shell.centralWidget().layout().insertWidget(1, self.notice)
        self.stack = PageStack()
        self.stack.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.page_scroll = self.shell.auth_scroll
        self.page_scroll.setObjectName('page_scroll')
        self.page_scroll.setWidget(self.stack)
        self.configure_page = self.create_configure()
        self.login_page = self.create_login()
        self.register_page = self.create_register()
        self.code_page = self.create_code()
        self.password_page = self.create_password()
        self.setup_page = self.create_setup()
        self.catalog_page = self.create_catalog()
        self.detail_page = self.create_detail()
        for page in (self.configure_page, self.login_page, self.register_page, self.code_page,
                     self.password_page, self.setup_page, self.catalog_page, self.detail_page):
            self.stack.addWidget(page)
        self.show_page(self.configure_page)
        self.restore_window_geometry()
        self.update_storage_notice()
        server = server or (self.config.load() if self.config is not None else '')
        if server:
            self.server_input.setText(server)
            self.connect_server()

    def showEvent(self, event):
        super().showEvent(event)
        handle = self.windowHandle()
        if handle is not None and not getattr(self, '_screen_connected', False):
            handle.screenChanged.connect(self.update_screen_bounds)
            self._screen_connected = True
        self.update_screen_bounds(handle.screen() if handle is not None else QGuiApplication.primaryScreen())

    def update_screen_bounds(self, screen):
        if screen is None: return
        area = screen.availableGeometry()
        if area.width() <= 0 or area.height() <= 0: return
        # Qt использует логические пиксели: при большом DPI рабочая область
        # может быть меньше номинального минимума 1024×768.
        self.setMinimumSize(min(1024, area.width()), min(768, area.height()))
        self.resize(min(self.width(), area.width()), min(self.height(), area.height()))
        position = self.frameGeometry().topLeft()
        x = max(area.left(), min(position.x(), area.right() - self.width() + 1))
        y = max(area.top(), min(position.y(), area.bottom() - self.height() + 1))
        self.move(x, y)

    def restore_window_geometry(self):
        if self.geometry_settings is None: return
        try:
            value = self.geometry_settings.value('window/geometry')
            if not isinstance(value, QByteArray) or value.isEmpty() or value.size() > 8192:
                return
            if not self.restoreGeometry(value):
                return
            # На отключённом мониторе не оставляем окно недоступным.
            frame = self.frameGeometry()
            if not any(frame.intersects(screen.availableGeometry()) for screen in QGuiApplication.screens()):
                screen = QGuiApplication.primaryScreen()
                if screen: self.move(screen.availableGeometry().topLeft())
        except (RuntimeError, TypeError, ValueError):
            return

    def show_page(self, page):
        changing = self.stack.currentWidget() is not page
        if changing:
            if not self.operations.navigate():
                self.notice.setText('Дождитесь завершения текущего действия.')
                return False
            self.stack.setCurrentWidget(page)
        auth = page in (self.configure_page, self.login_page, self.register_page, self.code_page, self.password_page, self.setup_page)
        area = self.shell.auth_scroll if auth else self.shell.scroll
        if self.page_scroll is not area:
            self.page_scroll.takeWidget()
            self.page_scroll = area
            self.page_scroll.setObjectName('page_scroll')
            area.setWidget(self.stack)
        self.shell_stack.setCurrentIndex(0 if auth else 1)
        if changing:
            area.verticalScrollBar().setValue(0)
            area.horizontalScrollBar().setValue(0)
        if page is self.catalog_page: rid, params = 'events', {}
        elif page is self.detail_page: rid, params = 'event_details', {'event_id': self.current_event_id}
        elif page is self.register_page: rid, params = 'register', {}
        elif page is self.code_page: rid, params = 'two_factor', {}
        elif page is self.password_page: rid, params = 'password_change', {}
        else: rid, params = 'login', {}
        self.shell_context.router.record(rid, params)
        self.shell.refresh_chrome()
        self.stack.updateGeometry()
        return True

    def show_configuration(self):
        if self.api and self.api.tokens:
            self.notice.setText('Чтобы сменить сервер, сначала выйдите из сеанса.')
            return
        self.show_page(self.configure_page)

    def update_storage_notice(self):
        notes = []
        if self.api and not getattr(self.api.vault, 'available', True):
            notes.append('Безопасное хранилище ОС недоступно: сеанс только до закрытия приложения.')
        if self.config_warning:
            notes.append(self.config_warning)
        self.storage_notice.setText('\n'.join(notes))

    def toggle_theme(self):
        name = 'dark' if theme.T.name == 'light' else 'light'
        theme.apply(self._app(), name)

    @staticmethod
    def _app():
        from PySide6.QtWidgets import QApplication
        return QApplication.instance()

    def run_async(self, action, success, *, failure=None, message='Загрузка…', exclusive=False):
        ticket = self.operations.begin(exclusive=exclusive)
        if ticket is None:
            self.notice.setText('Дождитесь завершения текущего действия.')
            return None
        self.notice.setText(message)
        had_session = bool(self.api and self.api.tokens)
        holder = {}
        def done():
            self.operations.complete(ticket)
            task = holder.get('task')
            self.tasks.discard(task)
            if self.catalog_task is task: self.catalog_task = None
            if self.detail_task is task: self.detail_task = None
            if self.related_task is task: self.related_task = None
            if self.review_task is task: self.review_task = None
            if self.weather_task is task: self.weather_task = None
            if self.poster_task is task: self.poster_task = None
            if self.map_task is task: self.map_task = None
            if self.saved_filters_task is task: self.saved_filters_task = None
        def ok(value):
            if not self.operations.complete(ticket): return
            # Завершение параллельного чтения не должно стирать чужую ошибку.
            if self.notice.text() == message:
                self.notice.clear()
            success(value)
        def err(problem):
            if not self.operations.complete(ticket): return
            self.show_problem(problem)
            if had_session and problem.status == 401 and self.api and not self.api.tokens:
                self.clear_session_ui()
                self.show_page(self.login_page)
            if failure: failure(problem)
        task = start(action, ok, err, done)
        holder['task'] = task
        self.tasks.add(task)
        return task

    def show_problem(self, problem):
        text = problem.detail or problem.title
        if problem.request_id: text += '\nНомер запроса: ' + problem.request_id
        if problem.status == 403: text += '\nДля этого действия недостаточно прав или нужна дополнительная проверка.'
        if problem.status == 401 and problem.code != 'manual_retry_required': text += '\nПроверьте данные или войдите снова.'
        self.notice.setText(text)

    def create_configure(self):
        self.server_input = edit('server_url'); self.server_input.setPlaceholderText('https://адрес-сервера')
        form = card(label('Сертификат HTTPS проверяется. Пароли и токены в настройках не сохраняются.', 'muted'),
                    form_field('Адрес сервера', self.server_input),
                    button('Подключиться', self.connect_server), spacing=12, margins=24)
        self.server_input.returnPressed.connect(self.connect_server)
        return auth_page('Подключение к серверу', 'Укажите адрес для этого подключения', form)

    def connect_server(self):
        if self.operations.exclusive is not None:
            self.notice.setText('Дождитесь завершения текущего действия.'); return
        if self.api and self.api.tokens:
            self.notice.setText('Чтобы сменить сервер, сначала выйдите из сеанса.'); return
        try:
            url = server_url(self.server_input.text())
            if self.acceptance_url and url != self.acceptance_url:
                raise ValueError('В расходной проверке адрес сервера менять нельзя.')
            candidate = ApiClient(url, ca_bundle=self.ca_bundle, vault=Vault(url, self.vault_namespace))
        except ValueError as exc:
            self.notice.setText(str(exc)); return
        def connect():
            health = candidate.request('GET', '/health')
            if not isinstance(health, dict) or health.get('status') != 'ok':
                raise Problem(title='Ошибка подключения', detail='Сервер не подтвердил готовность API.')
            saved = True
            if not self.no_save_settings:
                try:
                    self.config.save(candidate.url)
                except OSError:
                    saved = False
            expired = False
            try:
                restored = candidate.restore()
            except Problem as problem:
                if problem.status != 401:
                    raise
                restored, expired = None, True
            return restored, saved, expired
        def connected(result):
            data, saved, expired = result
            self.api = candidate
            self.dictionaries = {}
            notes = (['Режим без сохранения: адрес сервера из настроек не читается и не сохраняется.']
                     if self.no_save_settings else [])
            if not saved: notes.append('Адрес сервера не удалось безопасно сохранить.')
            if expired: notes.append('Сохранённый сеанс истёк или отозван. Войдите снова.')
            self.config_warning = ' '.join(notes)
            self.update_storage_notice()
            self.restored(data)
        self.run_async(connect, connected, message='Подключение и восстановление сеанса…', exclusive=True)

    def restored(self, data):
        if data:
            self.authenticated(data)
        else:
            self.show_catalog()

    def create_login(self):
        from .prototype_views import LiveLoginScreen, centered
        return centered(LiveLoginScreen(self))

    def show_login(self):
        if not self.api: self.show_page(self.configure_page); return
        if self.show_page(self.login_page): self.login_name.setFocus()

    def submit_login(self):
        login, password = self.login_name.text(), self.login_password.text()
        self.login_name_error.setText('' if login else 'Введите логин или e-mail')
        self.login_password_error.setText('' if password else 'Введите пароль')
        if not login or not password: return
        def errors(problem):
            self.login_name_error.setText(problem.fields.get('login', ''))
            self.login_password_error.setText(problem.fields.get('password', ''))
            if problem.fields.get('login'): self.login_name.setFocus()
            elif problem.fields.get('password'): self.login_password.setFocus()
        self.run_async(lambda: self.api.login(login, password), self.login_result, failure=errors, message='Выполняется вход…', exclusive=True)

    def login_result(self, data):
        if data.get('two_factor_required'):
            self.challenge = data['challenge_token']; self.code_input.clear(); self.show_page(self.code_page); self.code_input.setFocus()
        else:
            self.authenticated(data)

    def authenticated(self, data):
        self.challenge = ''
        self.login_password.clear()
        self.reg_password.clear(); self.reg_confirm.clear()
        user = data.get('user') or {}
        self.shell_context.session.user = dict(user, full_name=str(user.get('full_name') or user.get('login') or 'Пользователь'))
        role = user.get('role')
        self.shell_context.session.role = role if role in ('user', 'organizer', 'moderator', 'admin') else 'user'
        self.shell_context.session.changed.emit()
        self.update_storage_notice()
        if data.get('must_change_password'):
            self.restricted = 'password'
            self.pending_setup = bool(data.get('two_factor_setup_required'))
            self.show_page(self.password_page)
        elif data.get('two_factor_setup_required'):
            self.restricted = 'setup'
            self.begin_setup()
        else:
            self.restricted = ''
            self.show_catalog()

    def create_register(self):
        from .prototype_views import LiveRegisterScreen, centered
        return centered(LiveRegisterScreen(self))

    def show_register(self):
        if self.show_page(self.register_page): self.reg_inputs['login'][0].setFocus()

    def submit_register(self):
        data = {name: widgets[0].text() for name, widgets in self.reg_inputs.items()}
        errors = register_errors(data)
        self.set_field_errors(self.reg_inputs, errors)
        agreed = self.reg_agree.isChecked()
        self.reg_agree_error.setText('' if agreed else 'Подтвердите согласие с условиями использования.')
        self.reg_agree_error.setVisible(not agreed)
        mismatch = not self.reg_confirm.text() or self.reg_confirm.text() != data['password']
        self.reg_confirm_error.setText('Пароли не совпадают' if mismatch else '')
        if errors or not agreed: return
        if mismatch: self.reg_confirm.setFocus(); return
        city_id = self.reg_city.currentData()
        if city_id is not None: data['city_id'] = city_id
        self.run_async(lambda: self.api.register(data), self.authenticated,
                       failure=lambda problem: self.set_field_errors(self.reg_inputs, problem.fields), message='Регистрация…', exclusive=True)

    @staticmethod
    def set_field_errors(inputs, errors):
        for name, (_, error) in inputs.items(): error.setText(errors.get(name, ''))
        for name, (field, _) in inputs.items():
            if name in errors: field.setFocus(); break

    def create_code(self):
        from .prototype_views import LiveTwoFactorScreen, centered
        return centered(LiveTwoFactorScreen(self))

    def submit_code(self):
        code = self.code_input.text()
        if len(code) != 6 or not code.isascii() or not code.isdigit(): self.code_error.setText('Введите шесть цифр.'); return
        self.code_error.clear()
        self.run_async(lambda: self.api.verify_code(self.challenge, code), self.authenticated,
                       failure=lambda problem: self.code_error.setText(problem.fields.get('code', '')), exclusive=True)

    def create_password(self):
        from .prototype_views import LivePasswordChangeScreen, centered
        return centered(LivePasswordChangeScreen(self))

    def submit_password(self):
        old, new = self.current_password.text(), self.new_password.text()
        error = password_error(new)
        self.current_password_error.setText('' if old else 'Введите текущий пароль.')
        self.new_password_error.setText(error)
        mismatch = not self.confirm_password.text() or self.confirm_password.text() != new
        self.confirm_password_error.setText('Пароли не совпадают' if mismatch else '')
        if not old or error: return
        if mismatch: self.confirm_password.setFocus(); return
        def field_errors(problem):
            self.current_password_error.setText(problem.fields.get('current_password', ''))
            self.new_password_error.setText(problem.fields.get('new_password', ''))
            if problem.fields.get('current_password'): self.current_password.setFocus()
            elif problem.fields.get('new_password'): self.new_password.setFocus()
        def done(_):
            self.current_password.clear(); self.new_password.clear(); self.confirm_password.clear()
            if self.pending_setup:
                self.restricted = 'setup'; self.begin_setup()
            else:
                self.restricted = ''; self.show_catalog()
        self.run_async(lambda: self.api.request('POST', '/auth/password', payload={'current_password': old, 'new_password': new}, authenticated=True), done, failure=field_errors, exclusive=True)

    def create_setup(self):
        self.setup_secret = label(''); self.setup_code = edit('setup_code'); self.setup_code.setMaxLength(6)
        self.setup_code_error = label('', 'error')
        form = card(label('Добавьте секрет в приложение-аутентификатор и введите код. Не передавайте секрет другим.', 'muted'),
                    self.setup_secret, form_field('Код подтверждения', self.setup_code, self.setup_code_error),
                    button('Включить двухфакторную проверку', self.enable_setup),
                    button('Получить новый секрет', self.retry_setup, 'secondary'), spacing=12, margins=24)
        return auth_page('Подключение 2FA', '', form)

    def begin_setup(self):
        if not self.show_page(self.setup_page): return
        self.setup_secret.clear(); self.setup_code.clear()
        self.run_async(lambda: self.api.request('POST', '/me/2fa/setup', authenticated=True),
                       lambda result: self.setup_secret.setText('Секрет: ' + result['secret']), exclusive=True)

    def retry_setup(self):
        message = ('Новый секрет может заменить ранее выданный. Если результат предыдущего запроса '
                   'неизвестен, проверьте состояние двухфакторной защиты перед продолжением. Продолжить?')
        if QMessageBox.question(self, 'Новый секрет 2FA', message) == QMessageBox.Yes:
            self.begin_setup()

    def enable_setup(self):
        code = self.setup_code.text()
        if len(code) != 6 or not code.isascii() or not code.isdigit(): self.setup_code_error.setText('Введите шесть цифр.'); return
        self.setup_code_error.clear()
        def done(_):
            self.setup_secret.clear(); self.setup_code.clear(); self.restricted = ''; self.show_catalog()
        self.run_async(lambda: self.api.request('POST', '/me/2fa/enable', payload={'code': code}, authenticated=True), done,
                       failure=lambda problem: self.setup_code_error.setText(problem.fields.get('code', '')), exclusive=True)

    def clear_session_ui(self):
        self.shell_context.session.user = None; self.shell_context.session.role = 'guest'
        self.shell_context.session.changed.emit(); self.restricted = ''
        self.challenge = ''; self.pending_setup = False
        self.code_input.clear(); self.setup_code.clear(); self.setup_secret.clear()
        self.current_password.clear(); self.new_password.clear(); self.confirm_password.clear()
        self.saved_filters.clear(); self.saved_filters.addItem('Мои фильтры', None)

    def logout(self):
        def finish(_=None):
            self.clear_session_ui(); self.show_catalog()
        def failed(problem):
            finish()
            if problem.title == 'Хранилище недоступно':
                message = 'Не удалось подтвердить удаление сеанса из системного хранилища. Проверьте хранилище ОС и завершите сеанс на сервере.'
            else:
                message = 'Локальный выход выполнен, но серверный сеанс не подтверждён как завершённый. Проверьте сеть и завершите сеанс в профиле.'
            if problem.request_id: message += ' Номер запроса: ' + problem.request_id
            self.notice.setText(message)
            QMessageBox.warning(self, 'Выход', message + ('\n' + problem.detail if problem.detail else ''))
        self.run_async(self.api.logout, finish, failure=failed, message='Завершение сеанса…', exclusive=True)

    def create_catalog(self):
        from .prototype_views import LiveEventsScreen
        return LiveEventsScreen(self)

    def show_catalog(self):
        if not self.api: self.show_page(self.configure_page); return
        if self.restricted:
            self.notice.setText('Сначала завершите обязательную проверку безопасности.')
            self.show_page(self.password_page if self.restricted == 'password' else self.setup_page)
            return
        if not self.show_page(self.catalog_page): return
        if not self.dictionaries:
            api = self.api
            self.run_async(lambda: api.request('GET','/dictionaries'), self.set_dictionaries)
        else:
            self.load_events(1)
            self.load_saved_filters()

    def set_dictionaries(self, data):
        self.dictionaries = data
        current_city = self.reg_city.currentData()
        self.reg_city.clear(); self.reg_city.addItem('Не указан', None)
        for city in data.get('cities', []): self.reg_city.addItem(city['name'], city['id'])
        idx = self.reg_city.findData(current_city)
        if idx >= 0: self.reg_city.setCurrentIndex(idx)
        for key, name in [('city_id','cities'),('category_id','categories'),('interest_id','interests')]:
            combo = self.filters[key]; combo.blockSignals(True)
            combo.clear(); combo.addItem({'category_id':'Все категории','city_id':'Все города','interest_id':'Любой интерес'}[key], None)
            for item in data.get(name, []): combo.addItem(item['name'], item['id'])
            combo.blockSignals(False)
        self.load_events(1)
        self.load_saved_filters()

    def reset_filters(self):
        self.catalog_page.write_filters({})
        self.saved_filters.setCurrentIndex(0)
        self.table_sort = []
        self.load_events(1)

    def catalog_params(self, page, *, focus_errors=True):
        if page < 1: return None
        f = self.catalog_page.read_filters()
        if f['date_from'] and f['date_to'] and f['date_from'] > f['date_to']:
            self.notice.setText('Начало периода позже конца.')
            if focus_errors: self.catalog_page.f_from.setFocus()
            return None
        if f['price_from'] is not None and f['price_to'] is not None and f['price_from'] > f['price_to']:
            self.notice.setText('Цена от больше цены до.')
            if focus_errors: self.catalog_page.f_pfrom.setFocus()
            return None
        sort = {'date':'start_at', 'rating':'-rating_avg', 'price':'price_min'}[f['sort']]
        params = {'page': page, 'sort': ','.join(self.table_sort) if self.table_sort else sort}
        for key in ('q', 'category_id', 'city_id', 'interest_id', 'venue_id', 'organizer_id'):
            if f.get(key): params[key] = f[key]
        for key in ('date_from','date_to'):
            if f[key]: params[key] = f[key].isoformat()
        for source, target in (('price_from','price_min'), ('price_to','price_max'), ('age','age_max')):
            if f[source] is not None: params[target] = str(f[source])
        if f['only_free']: params['has_tickets'] = 'true'
        return params

    def load_events(self, page, *, focus_errors=True):
        self.search_timer.stop()
        params = self.catalog_params(page, focus_errors=focus_errors)
        if params is None: return
        if self.catalog_task: self.catalog_task.cancel()
        self.results_current = False
        self.pager.setEnabled(False); self.result_info.setText('Загрузка…')
        def failed(problem):
            self.result_info.setText('Не удалось загрузить каталог. Если ниже есть результаты, это прежний список; повторите поиск.')
            self.pager.set_total(self.pager.total, self.page); self.pager.setEnabled(True)
        api = self.api
        self.catalog_task = self.run_async(lambda: api.request('GET','/events',params=params), self.render_events, failure=failed)

    def load_saved_filters(self):
        if self.saved_filters_task: self.saved_filters_task.cancel()
        self.saved_filters.blockSignals(True)
        self.saved_filters.clear(); self.saved_filters.addItem('Мои фильтры', None)
        self.saved_filters.blockSignals(False)
        if not self.api or not self.api.tokens: return
        def loaded(items):
            for item in items:
                if isinstance(item, dict) and item.get('id') is not None:
                    self.saved_filters.addItem(str(item.get('name') or 'Без названия'), item)
        api = self.api
        self.saved_filters_task = self.run_async(
            lambda: api.request('GET', '/me/filters', params={'screen': 'events'}, authenticated=True),
            loaded, message='Загрузка сохранённых фильтров…')

    def open_save_filter_dialog(self):
        if not self.api or not self.api.tokens:
            self.notice.setText('Для сохранения фильтра войдите в аккаунт.'); return
        if self.catalog_params(1) is None: return
        from ux.prototype.app.screens.catalog import save_filter_dialog
        dlg = save_filter_dialog(self.catalog_page.ctx, {'filters': self.catalog_page.read_filters()})
        self.filter_dialog = dlg
        dlg.show_modal()

    def save_filter(self, name, on_saved=None):
        if not self.api or not self.api.tokens:
            self.notice.setText('Для сохранения фильтра войдите в аккаунт.'); return
        name = name.strip()
        if not name:
            self.notice.setText('Введите название фильтра.'); return
        params = self.catalog_params(1)
        if params is None: return
        params.pop('page')
        payload = {'name': name, 'screen': 'events', 'filter_params': params, 'is_default': False}
        def saved(_):
            if on_saved: on_saved()
            self.load_saved_filters()
        self.run_async(lambda: self.api.request('POST', '/me/filters', payload=payload, authenticated=True),
                       saved, message='Сохранение фильтра…', exclusive=True)

    def apply_filter(self):
        from datetime import date
        item = self.saved_filters.currentData()
        if not isinstance(item, dict) or not isinstance(item.get('filter_params'), dict): return
        p = item['filter_params']
        def parsed_date(key):
            try: return date.fromisoformat(str(p[key])) if p.get(key) else None
            except ValueError: return None
        f = {'q': p.get('q', ''), 'category_id': p.get('category_id'), 'city_id': p.get('city_id'),
             'interest_id': p.get('interest_id'), 'date_from': parsed_date('date_from'), 'date_to': parsed_date('date_to'),
             'price_from': int(p.get('price_min') or 0), 'price_to': int(p.get('price_max') or 0),
             'age': int(p['age_max']) if p.get('age_max') is not None else None,
             'only_free': str(p.get('has_tickets', '')).lower() == 'true',
             'sort': {'start_at':'date','-rating_avg':'rating','price_min':'price'}.get(p.get('sort'), 'date')}
        self.catalog_page.write_filters(f)
        self.table_sort = []
        self.load_events(1)

    def delete_filter(self):
        item = self.saved_filters.currentData()
        if not self.api or not self.api.tokens or not isinstance(item, dict) or not isinstance(item.get('id'), int): return
        if QMessageBox.question(self, 'Удалить фильтр', 'Удалить выбранный сохранённый фильтр?') != QMessageBox.Yes: return
        self.run_async(lambda: self.api.request('DELETE', f"/me/filters/{item['id']}", authenticated=True),
                       lambda _: self.load_saved_filters(), message='Удаление фильтра…', exclusive=True)

    def render_events(self, data):
        self.results_current = True
        self.page, self.pages = data['page'], data['pages']
        self.pager.size = data.get('page_size') or self.pager.size
        self.pager.set_total(data['total'], self.page); self.pager.setEnabled(True)
        self.result_info.setText(f"Найдено: {data['total']}" if data['total'] else 'По вашему запросу ничего не найдено.')
        screen = self.catalog_page
        screen.results = [screen.db.event(x) for x in data['items']]
        screen.render()
        if screen.mode == 'cards' and screen.results:
            self.results = screen.box.layout().itemAt(0).widget()
            self.result_layout = self.results.layout()

    @staticmethod
    def configure_wrapping_table(table):
        timer = QTimer(table); timer.setSingleShot(True)
        def reflow():
            table.resizeRowsToContents()
            height = table.horizontalHeader().height() + sum(table.rowHeight(i) for i in range(table.rowCount())) + 4
            if table.horizontalScrollBar().maximum(): height += table.horizontalScrollBar().sizeHint().height()
            table.setFixedHeight(min(720, max(80, height)))
        timer.timeout.connect(reflow)
        table.horizontalHeader().sectionResized.connect(lambda *_: timer.start(0))
        table.horizontalHeader().sectionClicked.connect(lambda *_: timer.start(0))
        table.reflow_timer = timer

    def configure_live_event_table(self, table):
        self.event_table = table
        table.horizontalHeader().sectionClicked.disconnect(table._on_header)
        table.horizontalHeader().sectionClicked.connect(self.sort_event_column)
        table.setContextMenuPolicy(Qt.NoContextMenu)  # встроенный прототипный CSV не защищает от формул
        table.setWordWrap(True)
        table.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.configure_wrapping_table(table)
        table.reflow_timer.start(0)

    def sort_event_column(self, column):
        keys = {0: 'title', 2: 'start_at', 5: 'price_min', 6: 'rating_avg'}
        key = keys.get(column)
        if key is None: return
        shift = bool(QGuiApplication.keyboardModifiers() & Qt.ShiftModifier)
        active = self.table_sort
        current = next((s for s in active if s.lstrip('-') == key), None)
        reverse = current is not None and not current.startswith('-')
        remaining = [s for s in active if s.lstrip('-') != key] if shift else []
        self.table_sort = remaining + [('-' if reverse else '') + key]
        self.load_events(1)

    def export_selected_events(self):
        import csv
        if not self.results_current:
            self.notice.setText('Обновите каталог перед экспортом.'); return
        table = getattr(self, 'event_table', None)
        if table is None: return
        rows = sorted({index.row() for index in table.selectionModel().selectedRows()})
        if not rows: rows = list(range(table.rowCount()))
        if not rows:
            self.notice.setText('Нет строк для экспорта.'); return
        path, _ = QFileDialog.getSaveFileName(self, 'Экспорт выбранных строк', '', 'CSV (*.csv)')
        if not path: return
        try:
            with open(path, 'w', encoding='utf-8-sig', newline='') as stream:
                writer = csv.writer(stream)
                writer.writerow([table.horizontalHeaderItem(c).text() for c in range(table.columnCount())])
                for row in rows:
                    values = [table.item(row, c).text() for c in range(table.columnCount())]
                    writer.writerow([("'" + x) if x.lstrip().startswith(('=', '+', '-', '@')) else x for x in values])
            self.notice.setText('Строки текущей страницы сохранены в CSV.')
        except OSError:
            self.notice.setText('Не удалось сохранить CSV. Проверьте путь и права доступа.')

    def create_detail(self):
        page = QWidget()
        page.setObjectName('eventDetailHost')
        layout = QVBoxLayout(page); layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(label('Выберите мероприятие.', 'muted'))
        return page

    def _replace_detail(self, widget):
        layout = self.detail_page.layout()
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        layout.addWidget(widget)
        self.detail_page.updateGeometry(); self.stack.updateGeometry()

    def open_event(self, event_id):
        if event_id is None or not self.api: return
        for task in (self.detail_task, self.related_task, self.review_task, self.weather_task, self.poster_task, self.map_task):
            if task: task.cancel()
        previous_event_id = self.current_event_id
        self.current_event_id = event_id
        if not self.show_page(self.detail_page):
            self.current_event_id = previous_event_id
            return
        self.poster_url = self.event_map_url = self.event_source_url = self.map_tile_data = None
        self.detail_title = label('Загрузка…', 'h1')
        self._replace_detail(self.detail_title)
        self.page_scroll.verticalScrollBar().setValue(0)
        api = self.api
        def failed(problem):
            self.detail_title.setText('Мероприятие не найдено' if problem.status == 404 else 'Не удалось загрузить мероприятие')
        self.detail_task = self.run_async(lambda: api.request('GET', f'/events/{event_id}'), self.render_detail, failure=failed)

    def render_detail(self, data):
        from .prototype_views import LiveEventDetailsScreen
        screen = LiveEventDetailsScreen(self, data)
        self._replace_detail(screen)
        self.detail_screen = screen
        self.detail_title, self.detail_description = screen.detail_title, screen.detail_description
        self.poster, self.map_image = screen.poster_widget, screen.map_image
        self.map_load_button, self.map_button = screen.map_load_button, screen.map_button
        self.ticket_table, self.detail_tickets = screen.ticket_table, screen.ticket_message
        self.ticket_stock_bar, self.ticket_stock_text = screen.ticket_stock_bar, screen.ticket_stock_text
        self.detail_weather = screen.weather_description
        self.poster_url, self.event_map_url, self.map_tile_data = screen.ctx.poster_url, screen.ctx.map_url, screen.ctx.map_tile
        self.event_source_url = screen.ctx.source_url
        self.review_zone = screen.db.zone
        self.review_page = 1; self.review_pages = 0
        event_id = data['id']; api = self.api
        def related():
            result = []
            for suffix in ('ticket-types', 'reviews'):
                try:
                    kw = {'params': {'page': 1, 'page_size': 4}} if suffix == 'reviews' else {}
                    result.append(api.request('GET', f'/events/{event_id}/{suffix}', **kw))
                except Problem as problem:
                    result.append(problem)
            return result
        def loaded(results):
            tickets, reviews = results
            if isinstance(tickets, Problem):
                self.detail_tickets.setText('Не удалось загрузить билеты.' + ((' Номер запроса: ' + tickets.request_id) if tickets.request_id else ''))
                self.ticket_stock_text.setText('Общий остаток неизвестен.')
            else:
                self.render_ticket_table(tickets)
            if isinstance(reviews, Problem):
                screen.db.review_state = 'Не удалось загрузить отзывы.' + ((' Номер запроса: ' + reviews.request_id) if reviews.request_id else '')
                self._refresh_reviews()
            else:
                self.render_reviews(reviews)
        def related_failed(problem):
            self.detail_tickets.setText('Не удалось загрузить билеты.')
            self.ticket_stock_text.setText('Общий остаток неизвестен.')
            screen.db.review_state = 'Не удалось загрузить отзывы.'
            self._refresh_reviews()
        self.related_task = self.run_async(related, loaded, failure=related_failed, message='Загрузка билетов и отзывов…')
        def weather_failed(problem):
            screen.weather_description.setText('Прогноз недоступен.' + ((' Номер запроса: ' + problem.request_id) if problem.request_id else ''))
        self.weather_task = self.run_async(
            lambda: api.request('GET', f'/events/{event_id}/weather'),
            self.render_weather, failure=weather_failed, message='Загрузка прогноза…')

    def render_weather(self, result):
        from .formatting import source_text
        screen = self.detail_screen
        if not isinstance(result, dict) or not result.get('available'):
            screen.weather_temp.setText('')
            screen.weather_description.setText(str((result or {}).get('message') or 'Прогноз недоступен.'))
            screen.weather_source.setText('')
            return
        maximum, minimum, chance = result.get('temperature_max'), result.get('temperature_min'), result.get('precipitation_probability')
        screen.weather_temp.setText(f'{maximum:g}°' if isinstance(maximum, (int, float)) and not isinstance(maximum, bool) else '—')
        screen.weather_description.setText(str(result.get('description') or 'Условия не указаны'))
        details = []
        if minimum is not None: details.append(f'Минимум: {minimum} °C')
        if chance is not None: details.append(f'Вероятность осадков: {chance}%')
        details.append(source_text({'name': result.get('source'), 'fetched_at': result.get('fetched_at'),
                                    'stale': result.get('stale')}, self.review_zone))
        screen.weather_source.setText(' · '.join(details))

    def render_ticket_table(self, data):
        from decimal import Decimal, InvalidOperation
        rows = []
        status = {'on_sale': ('В продаже', 'success'), 'not_started': ('Продажа не началась', 'warning'),
                  'ended': ('Продажа завершена', 'neutral'), 'sold_out': ('Распродано', 'error')}
        for item in data.get('items', []) if isinstance(data, dict) else []:
            try: cost = Decimal(str(item.get('price'))) if item.get('price') is not None else None
            except (InvalidOperation, TypeError): cost = None
            left = item.get('quantity_available')
            rows.append({'name': str(item.get('name') or 'Тип не указан'), 'price': cost,
                         'left': left if type(left) is int and left >= 0 else 'Неизвестно',
                         'state': status.get(item.get('sale_status'), ('Статус неизвестен', 'neutral'))})
        self.ticket_table.set_rows(rows)
        self.ticket_table.setVisible(bool(rows))
        self.detail_tickets.setVisible(not rows)
        self.detail_tickets.setText('Информация о типах билетов отсутствует.' if not rows else '')
        stock = ticket_stock(data)
        if stock is None:
            self.ticket_stock_text.setText('Общий остаток неизвестен.'); self.ticket_stock_bar.hide()
        else:
            available, total = stock
            self.ticket_stock_text.setText(f'Доступно {available} из {total} билетов активных типов (с учётом резерва).')
            self.ticket_stock_bar.setRange(0, max(1, min(total, 2147483647)))
            self.ticket_stock_bar.setValue(min(available, self.ticket_stock_bar.maximum()))
            self.ticket_stock_bar.show()
        self.ticket_table.reflow_timer.start(0)

    def _refresh_reviews(self):
        screen = self.detail_screen
        panel = screen.reviews_block(screen.e)
        screen.detail_left.layout().replaceWidget(screen.review_panel, panel)
        screen.review_panel.deleteLater(); screen.review_panel = panel
        screen.detail_left.updateGeometry()

    def render_reviews(self, data):
        screen = self.detail_screen
        screen.db.reviews = data.get('items', []) if isinstance(data, dict) and isinstance(data.get('items'), list) else []
        screen.db.review_state = '' if screen.db.reviews else 'Пока нет опубликованных отзывов.'
        self.review_page = data.get('page', 1) if isinstance(data, dict) else 1
        self.review_pages = data.get('pages', 0) if isinstance(data, dict) else 0
        screen.db.review_page, screen.db.review_pages = self.review_page, self.review_pages
        self._refresh_reviews()

    def load_reviews(self, page):
        if not self.api or not self.current_event_id or page < 1 or page > self.review_pages: return
        if self.review_task: self.review_task.cancel()
        screen = self.detail_screen
        screen.db.review_state = 'Загрузка отзывов…'; self._refresh_reviews()
        api, event_id = self.api, self.current_event_id
        def failed(problem):
            screen.db.review_state = 'Не удалось загрузить отзывы.' + ((' Номер запроса: ' + problem.request_id) if problem.request_id else '')
            self._refresh_reviews()
        self.review_task = self.run_async(lambda: api.request('GET', f'/events/{event_id}/reviews', params={'page': page, 'page_size': 4}),
                                          self.render_reviews, failure=failed, message='Загрузка отзывов…')

    def load_poster(self):
        from urllib.parse import urlsplit
        url = self.poster_url
        if not url: return
        host = urlsplit(url).hostname
        if QMessageBox.question(self, 'Внешняя афиша',
                f'Загрузить афишу с внешнего сайта {host}? Токены приложения не передаются.') != QMessageBox.Yes:
            return
        if self.poster_task: self.poster_task.cancel()
        self.poster.clear_image('Загрузка афиши…')
        def load():
            try: return fetch_poster(url)
            except ValueError as exc: raise Problem(title='Афиша недоступна', detail=str(exc)) from None
        def loaded(payload):
            buf = QBuffer(); buf.setData(QByteArray(payload)); buf.open(QIODevice.ReadOnly)
            reader = QImageReader(buf); reader.setAutoTransform(True)
            size = reader.size()
            if not size.isValid() or size.width() * size.height() > 16000000:
                self.poster.clear_image('Формат афиши не поддерживается или изображение слишком велико.'); return
            image = reader.read()
            if image.isNull(): self.poster.clear_image('Не удалось прочитать афишу.'); return
            self.poster.set_image(image)
        self.poster_task = self.run_async(load, loaded, failure=lambda p: self.poster.clear_image(p.detail), message='Загрузка афиши…')

    def load_event_map(self):
        tile = self.map_tile_data
        if not tile: return
        if QMessageBox.question(self, 'Внешняя карта',
                'Загрузить один фрагмент карты с OpenStreetMap? Сервис получит координаты области и ваш IP-адрес.') != QMessageBox.Yes:
            return
        if self.map_task: self.map_task.cancel()
        self.map_image.clear_image('Загрузка карты…')
        def load():
            try: return fetch_poster(tile[0])
            except ValueError as exc: raise Problem(title='Карта недоступна', detail=str(exc)) from None
        def loaded(payload):
            buf = QBuffer(); buf.setData(QByteArray(payload)); buf.open(QIODevice.ReadOnly)
            reader = QImageReader(buf)
            if reader.size().width() != 256 or reader.size().height() != 256:
                self.map_image.clear_image('Фрагмент карты имеет неподдерживаемый размер.'); return
            image = reader.read()
            if image.isNull(): self.map_image.clear_image('Не удалось прочитать карту.'); return
            image = image.convertToFormat(QImage.Format_ARGB32)
            painter = QPainter(image); painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(QPen(QColor('white'), 3)); painter.setBrush(QColor('#b91c1c'))
            painter.drawEllipse(round(tile[1][0] * 255) - 6, round(tile[1][1] * 255) - 6, 12, 12)
            painter.end(); self.map_image.set_image(image)
        self.map_task = self.run_async(load, loaded, failure=lambda p: self.map_image.clear_image(p.detail), message='Загрузка карты…')

    def open_event_map(self):
        if self.event_map_url:
            QDesktopServices.openUrl(QUrl(self.event_map_url))

    def open_event_source(self):
        from urllib.parse import urlsplit
        if not self.event_source_url: return
        host = urlsplit(self.event_source_url).hostname
        if QMessageBox.question(self, 'Внешний источник', f'Открыть внешний сайт {host} в браузере?') == QMessageBox.Yes:
            QDesktopServices.openUrl(QUrl(self.event_source_url))

    def focus_search(self):
        if self.api and not self.restricted and self.show_page(self.catalog_page): self.search.setFocus()

    def refresh_current(self):
        if self.stack.currentWidget() == self.catalog_page and self.api: self.load_events(self.page)
        elif self.stack.currentWidget() == self.detail_page and self.api: self.open_event(self.current_event_id)

    def closeEvent(self, event):
        if not self.operations.close():
            self.notice.setText('Дождитесь завершения текущего действия перед закрытием окна.')
            event.ignore()
            return
        for task in list(self.tasks): task.cancel()
        try:
            if self.geometry_settings is not None:
                self.geometry_settings.setValue('window/geometry', self.saveGeometry())
                self.geometry_settings.sync()
        except (RuntimeError, TypeError, ValueError):
            pass
        super().closeEvent(event)
