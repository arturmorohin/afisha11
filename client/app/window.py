"""Доступная оболочка и первые экраны реального API (без демо-подмены)."""
from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication, QImage, QImageReader, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QAbstractItemView, QFileDialog, QMainWindow, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ux.prototype.app import theme
from ux.prototype.app.widgets.basic import FlowLayout, CardGrid, ClickableFrame, Poster, STRETCH, card, col, row, line_edit
from ux.prototype.app.screens.common import TwoCol
from .api import ApiClient, Problem, Vault, server_url
from .config import ConfigStore
from .operations import Operations
from .media import external_https, fetch_poster, map_tile, map_url
from .formatting import moment, price, event_detail_sections, ticket_details, ticket_rows, ticket_stock, review_details, reviews_summary, weather_details, pagination_text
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
        root = QWidget()
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.side = QFrame(); self.side.setObjectName('sidebar'); self.side.setFixedWidth(theme.SIDEBAR_W)
        sl = QVBoxLayout(self.side); sl.setContentsMargins(10, 12, 10, 10); sl.setSpacing(6)
        sl.addWidget(label('АФИША 11', 'brand'))
        sl.addWidget(label('Мероприятия и билеты', 'small'))
        sl.addSpacing(18)
        sl.addWidget(label('АФИША', 'small'))
        sl.addWidget(button('Каталог мероприятий', self.show_catalog, 'nav'))
        sl.addWidget(button('Подключение', self.show_configuration, 'secondary'))
        self.login_button = button('Вход', self.show_login, 'secondary'); sl.addWidget(self.login_button)
        self.logout_button = button('Выйти', self.logout, 'secondary'); sl.addWidget(self.logout_button)
        sl.addStretch()
        sl.addWidget(button('Светлая / тёмная тема', self.toggle_theme, 'ghost'))
        layout.addWidget(self.side)
        main = QWidget(); main.setObjectName('screenHost')
        main_outer = QVBoxLayout(main); main_outer.setContentsMargins(0, 0, 0, 0); main_outer.setSpacing(0)
        self.topbar = QFrame(); self.topbar.setObjectName('topbar')
        top = QHBoxLayout(self.topbar); top.setContentsMargins(24, 8, 24, 8)
        self.breadcrumb = label('Афиша 11', 'small'); top.addWidget(self.breadcrumb); top.addStretch(1)
        self.identity = label('Гость', 'muted'); top.addWidget(self.identity)
        main_outer.addWidget(self.topbar)
        main_body = QWidget(); ml = QVBoxLayout(main_body); ml.setContentsMargins(28, 18, 28, 18); ml.setSpacing(10)
        main_outer.addWidget(main_body, 1)
        self.storage_notice = label('', 'muted'); self.storage_notice.setObjectName('storage_notice'); ml.addWidget(self.storage_notice)
        self.notice = label('', 'muted'); self.notice.setObjectName('notice'); ml.addWidget(self.notice)
        self.stack = QStackedWidget()
        self.page_scroll = QScrollArea(); self.page_scroll.setObjectName('page_scroll')
        self.page_scroll.setWidgetResizable(True); self.page_scroll.setFrameShape(QFrame.NoFrame); self.page_scroll.setWidget(self.stack); ml.addWidget(self.page_scroll, 1)
        layout.addWidget(main, 1)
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
        self.shortcut_search = QShortcut(QKeySequence('Ctrl+F'), self)
        self.shortcut_search.activated.connect(self.focus_search)
        self.shortcut_refresh = QShortcut(QKeySequence('F5'), self)
        self.shortcut_refresh.activated.connect(self.refresh_current)
        self.logout_button.hide()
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
        if self.stack.currentWidget() is not page:
            if not self.operations.navigate():
                self.notice.setText('Дождитесь завершения текущего действия.')
                return False
            self.stack.setCurrentWidget(page)
        auth = page in (self.configure_page, self.login_page, self.register_page, self.code_page, self.password_page, self.setup_page)
        self.side.setVisible(not auth); self.topbar.setVisible(not auth)
        self.breadcrumb.setText('Каталог мероприятий  ›  Карточка мероприятия' if page is self.detail_page else 'Афиша  ›  Каталог мероприятий')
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
            self.identity.setText('Гость'); self.show_catalog()

    def create_login(self):
        self.login_name = edit('login'); self.login_name.setPlaceholderText('Логин или e-mail')
        self.login_password = edit('password', True); self.login_password.setPlaceholderText('Пароль')
        self.login_name_error = label('', 'error'); self.login_password_error = label('', 'error')
        actions = row(button('Регистрация', self.show_register, 'accent'), STRETCH,
                      button('Войти как гость', self.show_catalog, 'secondary'), spacing=8)
        form = card(form_field('Логин', self.login_name, self.login_name_error),
                    form_field('Пароль', self.login_password, self.login_password_error),
                    button('Войти', self.submit_login), actions, spacing=12, margins=24)
        self.login_name.returnPressed.connect(self.submit_login)
        self.login_password.returnPressed.connect(self.submit_login)
        return auth_page('Вход в систему', 'Афиша мероприятий и билеты', form)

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
        self.reg_password.clear()
        user = data.get('user') or {}
        self.identity.setText(str(user.get('full_name') or user.get('login') or 'Пользователь'))
        self.login_button.hide(); self.logout_button.show()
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
        self.reg_inputs = {}; fields = []
        for name, caption, secret, hint in [
            ('login', 'Логин *', False, '3–20 символов: латинские буквы, цифры, подчёркивание'),
            ('email', 'E-mail *', False, ''), ('full_name', 'Имя и фамилия *', False, ''),
            ('password', 'Пароль *', True, 'Минимум 8 символов, заглавные и строчные буквы, цифра')]:
            field = edit('register_' + name, secret); error = label('', 'error')
            self.reg_inputs[name] = (field, error); fields.append(form_field(caption, field, error, hint))
        self.reg_password = self.reg_inputs['password'][0]
        form = card(*fields, button('Создать аккаунт', self.submit_register),
                    button('Уже есть аккаунт? Войти', self.show_login, 'link'), spacing=10, margins=24)
        return auth_page('Создание аккаунта', '', form)

    def show_register(self):
        if self.show_page(self.register_page): self.reg_inputs['login'][0].setFocus()

    def submit_register(self):
        data = {name: widgets[0].text() for name, widgets in self.reg_inputs.items()}
        errors = register_errors(data)
        self.set_field_errors(self.reg_inputs, errors)
        if errors: return
        self.run_async(lambda: self.api.register(data), self.authenticated,
                       failure=lambda problem: self.set_field_errors(self.reg_inputs, problem.fields), message='Регистрация…', exclusive=True)

    @staticmethod
    def set_field_errors(inputs, errors):
        for name, (_, error) in inputs.items(): error.setText(errors.get(name, ''))
        for name, (field, _) in inputs.items():
            if name in errors: field.setFocus(); break

    def create_code(self):
        self.code_input = edit('totp_code'); self.code_input.setMaxLength(6)
        self.code_error = label('', 'error')
        form = card(label('Введите шесть цифр из приложения-аутентификатора.', 'muted'),
                    form_field('Код подтверждения', self.code_input, self.code_error),
                    button('Подтвердить', self.submit_code), button('Назад', self.show_login, 'link'), spacing=12, margins=24)
        self.code_input.returnPressed.connect(self.submit_code)
        return auth_page('Подтверждение входа', '', form)

    def submit_code(self):
        code = self.code_input.text()
        if len(code) != 6 or not code.isascii() or not code.isdigit(): self.code_error.setText('Введите шесть цифр.'); return
        self.code_error.clear()
        self.run_async(lambda: self.api.verify_code(self.challenge, code), self.authenticated,
                       failure=lambda problem: self.code_error.setText(problem.fields.get('code', '')), exclusive=True)

    def create_password(self):
        self.current_password = edit('current_password', True); self.new_password = edit('new_password', True)
        self.current_password_error = label('', 'error'); self.new_password_error = label('', 'error')
        form = card(label('Для продолжения необходимо сменить временный пароль.', 'muted'),
                    form_field('Текущий пароль', self.current_password, self.current_password_error),
                    form_field('Новый пароль', self.new_password, self.new_password_error,
                               'Минимум 8 символов, заглавные и строчные буквы, цифра'),
                    button('Сохранить пароль', self.submit_password), spacing=12, margins=24)
        return auth_page('Смена пароля', '', form)

    def submit_password(self):
        old, new = self.current_password.text(), self.new_password.text()
        error = password_error(new)
        self.current_password_error.setText('' if old else 'Введите текущий пароль.')
        self.new_password_error.setText(error)
        if not old or error: return
        def field_errors(problem):
            self.current_password_error.setText(problem.fields.get('current_password', ''))
            self.new_password_error.setText(problem.fields.get('new_password', ''))
            if problem.fields.get('current_password'): self.current_password.setFocus()
            elif problem.fields.get('new_password'): self.new_password.setFocus()
        def done(_):
            self.current_password.clear(); self.new_password.clear()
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
        self.identity.setText('Гость'); self.logout_button.hide(); self.login_button.show(); self.restricted = ''
        self.challenge = ''; self.pending_setup = False
        self.code_input.clear(); self.setup_code.clear(); self.setup_secret.clear()
        self.current_password.clear(); self.new_password.clear()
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
        w = QWidget(); l = QVBoxLayout(w); l.setContentsMargins(0, 0, 0, 0); l.setSpacing(14)
        # F06: заголовок, переключатель вида и сохранение фильтра.
        heading = QWidget(); header = FlowLayout(heading, margin=0, hspacing=8, vspacing=8)
        header.addWidget(label('Каталог мероприятий', 'h1'))
        self.catalog_view = QComboBox(w); self.catalog_view.setAccessibleName('Вид каталога')
        self.catalog_view.addItems(['Карточки', 'Таблица']); self.catalog_view.hide()
        cards_button = button('Карточки', lambda: self.catalog_view.setCurrentIndex(0), 'chip')
        table_button = button('Таблица', lambda: self.catalog_view.setCurrentIndex(1), 'chip')
        for control in (cards_button, table_button): control.setCheckable(True); header.addWidget(control)
        def sync_view(index):
            cards_button.setChecked(index == 0); table_button.setChecked(index == 1)
        self.catalog_view.currentIndexChanged.connect(sync_view); sync_view(0)
        save_toggle = button('Сохранить фильтр', lambda: self.filter_save_panel.setVisible(not self.filter_save_panel.isVisible()), 'secondary')
        header.addWidget(save_toggle); l.addWidget(heading)

        self.search = edit('search'); self.search.setPlaceholderText('Название, площадка или категория (Ctrl+F)')
        self.search.setMinimumWidth(200)
        filters_box = QWidget(); grid = FlowLayout(filters_box, margin=0, hspacing=8, vspacing=8)
        grid.addWidget(self.search); self.filters = {}
        for key, title in [('category_id','Категория'),('city_id','Город'),('interest_id','Интерес')]:
            combo = QComboBox(); combo.setObjectName(key); combo.setAccessibleName(title)
            combo.addItem({'category_id':'Все категории','city_id':'Все города','interest_id':'Любой интерес'}[key], None)
            combo.setMinimumWidth(140); self.filters[key] = combo; grid.addWidget(combo)
        filters_extra = QWidget(); grid2 = FlowLayout(filters_extra, margin=0, hspacing=8, vspacing=8)
        self.filter_edits = {}; self.filter_errors = {}
        for key, title in [('date_from','Дата с'),('date_to','Дата по'),('price_min','Цена от'),('price_max','Цена до'),('age_max','Возраст до')]:
            field = edit(key); field.setMinimumWidth(130); error = label('', 'error')
            if key.startswith('date_'): field.setPlaceholderText('ГГГГ-ММ-ДД')
            grid2.addWidget(form_field(title, field, error)); self.filter_edits[key] = field; self.filter_errors[key] = error
        tools = QWidget(); toolrow = FlowLayout(tools, margin=0, hspacing=8, vspacing=8)
        self.has_tickets = QCheckBox('Только с билетами'); toolrow.addWidget(self.has_tickets)
        self.sort = QComboBox(); self.sort.setAccessibleName('Сортировка')
        for title, value in [('По дате','start_at'),('По названию','title'),('По цене','price_min'),('По рейтингу','-rating_avg')]: self.sort.addItem(title,value)
        toolrow.addWidget(label('Сортировка', 'small')); toolrow.addWidget(self.sort)
        self.saved_filters = QComboBox(); self.saved_filters.setAccessibleName('Сохранённые фильтры')
        self.saved_filters.addItem('Мои фильтры', None); toolrow.addWidget(self.saved_filters)
        toolrow.addWidget(button('Применить', self.apply_filter, 'secondary'))
        toolrow.addWidget(button('Сбросить', self.reset_filters, 'ghost'))
        self.filter_save_panel = QWidget(); save_row = FlowLayout(self.filter_save_panel, margin=0, hspacing=8, vspacing=8)
        self.saved_name = edit('saved_filter_name'); self.saved_name.setPlaceholderText('Название фильтра'); self.saved_name.setMaxLength(80)
        save_row.addWidget(self.saved_name); save_row.addWidget(button('Сохранить', self.save_filter, 'secondary'))
        save_row.addWidget(button('Удалить фильтр', self.delete_filter, 'ghost')); self.filter_save_panel.hide()
        l.addWidget(card(filters_box, filters_extra, tools, self.filter_save_panel, spacing=10, margins=14))

        self.search_timer = QTimer(self); self.search_timer.setSingleShot(True); self.search_timer.setInterval(300)
        self.search_timer.timeout.connect(lambda: self.load_events(1, focus_errors=False) if self.stack.currentWidget() is self.catalog_page and self.api else None)
        self.search.textEdited.connect(lambda _: self.search_timer.start())
        for field in self.filter_edits.values(): field.textEdited.connect(lambda _: self.search_timer.start())
        for combo in self.filters.values(): combo.activated.connect(lambda _: self.search_timer.start())
        self.has_tickets.clicked.connect(lambda _: self.search_timer.start())
        self.search.returnPressed.connect(lambda: self.load_events(1))
        self.sort.activated.connect(self.catalog_sort_changed)
        self.export_button = button('Экспорт в CSV', self.export_selected_events, 'secondary')
        self.export_button.setEnabled(False); self.export_button.hide(); l.addWidget(self.export_button, 0, Qt.AlignLeft)
        self.result_info = label('', 'muted'); l.addWidget(self.result_info)
        scroll = QScrollArea(); scroll.setFrameShape(QFrame.NoFrame); scroll.setWidgetResizable(True)
        self.results = QWidget()
        result_policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred); result_policy.setHeightForWidth(True)
        self.results.setSizePolicy(result_policy); self.result_layout = CardGrid(self.results, min_w=240, gap=14, max_cols=3)
        scroll.setWidget(self.results); scroll.setMinimumHeight(300)
        self.event_table = QTableWidget(0, 5); self.event_table.setAccessibleName('Таблица мероприятий')
        self.event_table.setHorizontalHeaderLabels(['Мероприятие', 'Дата', 'Город', 'Цена', 'Рейтинг'])
        self.event_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.event_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.event_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.event_table.horizontalHeader().setSectionsMovable(True)
        self.event_table.horizontalHeader().sectionClicked.connect(self.sort_event_column)
        self.event_table.cellActivated.connect(self.open_event_row)
        self.result_views = QStackedWidget(); self.result_views.addWidget(scroll); self.result_views.addWidget(self.event_table)
        self.catalog_view.currentIndexChanged.connect(self.result_views.setCurrentIndex)
        self.catalog_view.currentIndexChanged.connect(lambda index: self.export_button.setVisible(index == 1))
        self.catalog_view.currentIndexChanged.connect(lambda index: self.export_button.setEnabled(index == 1 and self.results_current))
        l.addWidget(self.result_views, 1)
        pag = QHBoxLayout(); self.page_label = label('', 'small'); pag.addWidget(self.page_label); pag.addStretch(1)
        self.prev = button('← Назад', lambda: self.load_events(self.page-1), 'secondary')
        self.next = button('Вперёд →', lambda: self.load_events(self.page+1), 'secondary')
        pag.addWidget(self.prev); pag.addWidget(self.next); l.addLayout(pag)
        return w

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
        for key, name in [('city_id','cities'),('category_id','categories'),('interest_id','interests')]:
            combo = self.filters[key]; combo.clear(); combo.addItem({'category_id':'Все категории','city_id':'Все города','interest_id':'Любой интерес'}[key], None)
            for item in data.get(name, []): combo.addItem(item['name'], item['id'])
        self.load_events(1)
        self.load_saved_filters()

    def reset_filters(self):
        self.search.clear()
        for c in self.filters.values(): c.setCurrentIndex(0)
        for field in self.filter_edits.values(): field.clear()
        self.has_tickets.setChecked(False)
        self.table_sort = []; self.sort.setCurrentIndex(0); self.load_events(1)

    def catalog_params(self, page, *, focus_errors=True):
        if page < 1: return None
        from datetime import date
        from decimal import Decimal, InvalidOperation
        errors = {}
        values = {key: field.text().strip() for key, field in self.filter_edits.items()}
        for key in ('date_from', 'date_to'):
            if values[key]:
                try: date.fromisoformat(values[key])
                except ValueError: errors[key] = 'Введите дату ГГГГ-ММ-ДД'
        if not errors and values['date_from'] and values['date_to'] and values['date_from'] > values['date_to']:
            errors['date_from'] = 'Начало позже конца'
        for key in ('price_min', 'price_max'):
            if values[key]:
                try:
                    value = Decimal(values[key])
                    if not value.is_finite() or value < 0: raise InvalidOperation
                except InvalidOperation: errors[key] = 'Укажите неотрицательную цену'
        if not errors and values['price_min'] and values['price_max'] and Decimal(values['price_min']) > Decimal(values['price_max']):
            errors['price_min'] = 'Цена от больше цены до'
        if values['age_max'] and (not values['age_max'].isascii() or not values['age_max'].isdigit() or int(values['age_max']) > 21):
            errors['age_max'] = 'Возраст от 0 до 21'
        for key, error in self.filter_errors.items(): error.setText(errors.get(key, ''))
        if errors:
            if focus_errors: next(self.filter_edits[key] for key in self.filter_edits if key in errors).setFocus()
            return None
        params = {'page': page, 'sort': ','.join(self.table_sort) if self.table_sort else self.sort.currentData()}
        if self.has_tickets.isChecked(): params['has_tickets'] = 'true'
        if self.search.text().strip(): params['q'] = self.search.text().strip()
        for key, combo in self.filters.items():
            if combo.currentData() is not None: params[key] = combo.currentData()
        for key, field in self.filter_edits.items():
            if field.text().strip(): params[key] = field.text().strip()
        return params

    def load_events(self, page, *, focus_errors=True):
        self.search_timer.stop()
        params = self.catalog_params(page, focus_errors=focus_errors)
        if params is None: return
        if self.catalog_task: self.catalog_task.cancel()
        self.results_current = False; self.export_button.setEnabled(False)
        self.result_info.setText('Загрузка…')
        def failed(problem):
            self.result_info.setText('Не удалось загрузить каталог. Если ниже есть результаты, это прежний список; повторите поиск.')
            for key, error in self.filter_errors.items(): error.setText(problem.fields.get(key, ''))
        api = self.api
        self.catalog_task = self.run_async(lambda: api.request('GET','/events',params=params), self.render_events, failure=failed)

    def load_saved_filters(self):
        if self.saved_filters_task: self.saved_filters_task.cancel()
        self.saved_filters.clear(); self.saved_filters.addItem('Мои фильтры', None)
        if not self.api or not self.api.tokens: return
        def loaded(items):
            for item in items:
                if isinstance(item, dict) and item.get('id') is not None:
                    self.saved_filters.addItem(str(item.get('name') or 'Без названия'), item)
        api = self.api
        self.saved_filters_task = self.run_async(
            lambda: api.request('GET', '/me/filters', params={'screen': 'events'}, authenticated=True),
            loaded, message='Загрузка сохранённых фильтров…')

    def save_filter(self):
        if not self.api or not self.api.tokens:
            self.notice.setText('Для сохранения фильтра войдите в аккаунт.'); return
        name = self.saved_name.text().strip()
        if not name:
            self.notice.setText('Введите название фильтра.'); self.saved_name.setFocus(); return
        params = self.catalog_params(1)
        if params is None: return
        params.pop('page'); params.pop('page_size', None)
        payload = {'name': name, 'screen': 'events', 'filter_params': params, 'is_default': False}
        def saved(_):
            self.saved_name.clear(); self.load_saved_filters()
        self.run_async(lambda: self.api.request('POST', '/me/filters', payload=payload, authenticated=True),
                       saved, message='Сохранение фильтра…', exclusive=True)

    def apply_filter(self):
        item = self.saved_filters.currentData()
        if not isinstance(item, dict) or not isinstance(item.get('filter_params'), dict):
            self.notice.setText('Выберите сохранённый фильтр.'); return
        params = item['filter_params']
        self.search.setText(str(params.get('q') or ''))
        for key, combo in self.filters.items():
            target = params.get(key)
            index = next((i for i in range(combo.count()) if str(combo.itemData(i)) == str(target)), 0)
            combo.setCurrentIndex(index)
        for key, field in self.filter_edits.items():
            value = params.get(key); field.setText('' if value is None else str(value))
        self.has_tickets.setChecked(str(params.get('has_tickets', '')).lower() == 'true')
        sort = params.get('sort') or 'start_at'
        index = self.sort.findData(sort)
        self.table_sort = [] if index >= 0 else [x for x in str(sort).split(',') if x.lstrip('-') in ('title', 'start_at', 'price_min', 'rating_avg')]
        self.sort.setCurrentIndex(max(0, index)); self.load_events(1)

    def delete_filter(self):
        item = self.saved_filters.currentData()
        if not self.api or not self.api.tokens:
            self.notice.setText('Для удаления фильтра войдите в аккаунт.'); return
        if not isinstance(item, dict) or not isinstance(item.get('id'), int):
            self.notice.setText('Выберите сохранённый фильтр.'); return
        if QMessageBox.question(self, 'Удалить фильтр', 'Удалить выбранный сохранённый фильтр?') != QMessageBox.Yes:
            return
        self.run_async(lambda: self.api.request('DELETE', f"/me/filters/{item['id']}", authenticated=True),
                       lambda _: self.load_saved_filters(), message='Удаление фильтра…', exclusive=True)

    def render_events(self, data):
        while self.result_layout.count():
            item = self.result_layout.takeAt(0)
            if item.widget(): item.widget().deleteLater()
        self.results_current = True; self.export_button.setEnabled(self.catalog_view.currentIndex() == 1 and bool(data['items']))
        self.page = data['page']; self.pages = data['pages']; self.page_label.setText(pagination_text(self.page, self.pages))
        self.prev.setEnabled(self.page > 1); self.next.setEnabled(self.page < self.pages)
        self.result_info.setText(f"Найдено: {data['total']}" if data['total'] else 'По вашему запросу ничего не найдено.')
        zones = {x['id']: x.get('timezone') for x in self.dictionaries.get('cities', [])}
        self.event_table.setRowCount(0)
        if not data['items']:
            self.result_layout.addWidget(card(label('Ничего не найдено', 'h3'),
                                              label('Измените условия поиска или сбросьте фильтры.', 'muted'),
                                              button('Сбросить фильтры', self.reset_filters, 'secondary'), margins=24))
        for item in data['items']:
            title = item.get('title') or 'Без названия'
            event_card = EventCard(item, zones.get(item.get('city_id')), self.open_event)
            self.result_layout.addWidget(event_card)
            row = self.event_table.rowCount(); self.event_table.insertRow(row)
            values = [title, moment(item.get('start_at'), zones.get(item.get('city_id'))), item.get('city_name') or 'Не указан',
                      price(item.get('price_min'), item.get('price_max')), str(item.get('rating_avg') if item.get('rating_avg') is not None else 'Нет оценок')]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(str(value)); cell.setData(Qt.UserRole, item['id']); self.event_table.setItem(row, column, cell)
        self.result_layout.invalidate(); self.results.updateGeometry()

    def catalog_sort_changed(self, _index):
        self.table_sort = []
        self.load_events(1)

    def sort_event_column(self, column):
        keys = {0: 'title', 1: 'start_at', 3: 'price_min', 4: 'rating_avg'}
        key = keys.get(column)
        if key is None: return
        shift = bool(QGuiApplication.keyboardModifiers() & Qt.ShiftModifier)
        active = self.table_sort or ([self.sort.currentData()] if shift and self.sort.currentData() else [])
        current = next((s for s in active if s.lstrip('-') == key), None)
        reverse = current is not None and not current.startswith('-')
        remaining = [s for s in active if s.lstrip('-') != key] if shift else []
        self.table_sort = remaining + [('-' if reverse else '') + key]
        self.load_events(1)

    def open_event_row(self, row, _column):
        cell = self.event_table.item(row, 0)
        if cell is not None: self.open_event(cell.data(Qt.UserRole))

    def export_selected_events(self):
        import csv
        if not self.results_current:
            self.notice.setText('Обновите каталог перед экспортом.'); return
        rows = sorted({index.row() for index in self.event_table.selectionModel().selectedRows()})
        if not rows: rows = list(range(self.event_table.rowCount()))
        if not rows:
            self.notice.setText('Нет строк для экспорта.'); return
        path, _ = QFileDialog.getSaveFileName(self, 'Экспорт выбранных строк', '', 'CSV (*.csv)')
        if not path: return
        try:
            with open(path, 'w', encoding='utf-8-sig', newline='') as stream:
                writer = csv.writer(stream)
                writer.writerow([self.event_table.horizontalHeaderItem(c).text() for c in range(self.event_table.columnCount())])
                for row in rows:
                    values = [self.event_table.item(row, c).text() for c in range(self.event_table.columnCount())]
                    # Не исполнять формулы, начинающиеся с небезопасных символов, в таблицах.
                    writer.writerow([("'" + x) if x.lstrip().startswith(('=', '+', '-', '@')) else x for x in values])
            self.notice.setText('Строки текущей страницы сохранены в CSV.')
        except OSError:
            self.notice.setText('Не удалось сохранить CSV. Проверьте путь и права доступа.')

    def create_detail(self):
        w = QWidget(); l = QVBoxLayout(w); l.setContentsMargins(0, 0, 0, 0); l.setSpacing(14)
        header = QWidget(); head = FlowLayout(header, margin=0, hspacing=8, vspacing=8)
        head.addWidget(button('← К каталогу', lambda: self.show_page(self.catalog_page), 'link'))
        head.addWidget(button('Обновить мероприятие', lambda: self.open_event(self.current_event_id), 'secondary'))
        l.addWidget(header)
        # F07: основная информация слева, остаток/погода/карта справа.
        self.event_banner = Poster('', None, '', None, h=180)
        self.poster = PosterLabel(); self.poster_button = button('Загрузить афишу', self.load_poster, 'secondary')
        self.detail_title = label('', 'h1')
        self.detail_text = label(''); self.detail_text.setObjectName('event_detail')
        self.detail_description = label(''); self.detail_source = label('', 'small')
        self.source_button = button('Открыть источник в браузере', self.open_event_source, 'secondary')
        self.detail_tickets = label('')
        self.ticket_table = QWidget(); self.ticket_table.setAccessibleName('Типы билетов')
        self.ticket_table_layout = QGridLayout(self.ticket_table); self.ticket_table_layout.setContentsMargins(0, 0, 0, 0)
        self.ticket_table_layout.setHorizontalSpacing(12); self.ticket_table_layout.setVerticalSpacing(8)
        for index, stretch in enumerate((4, 2, 2, 2)): self.ticket_table_layout.setColumnStretch(index, stretch)
        self.ticket_table.hide()
        self.detail_review_summary = label('')
        self.review_histogram = QWidget(); histogram = QFormLayout(self.review_histogram); self.review_bars = {}
        for stars in range(5, 0, -1):
            bar = QProgressBar(); bar.setAccessibleName(f'{stars} звёзд: количество оценок')
            bar.setFormat('%v'); histogram.addRow(f'{stars} ★', bar); self.review_bars[stars] = bar
        self.review_histogram.hide(); self.detail_reviews = label('')
        reviews_nav = QWidget(); nav = FlowLayout(reviews_nav, margin=0, hspacing=8, vspacing=8)
        self.review_prev = button('← Предыдущие отзывы', lambda: self.load_reviews(self.review_page - 1), 'secondary')
        self.review_next = button('Следующие отзывы →', lambda: self.load_reviews(self.review_page + 1), 'secondary')
        self.review_page_label = label(''); nav.addWidget(self.review_prev); nav.addWidget(self.review_page_label); nav.addWidget(self.review_next)
        left = col(self.event_banner, self.poster, self.poster_button, self.detail_title,
                   card(self.detail_text, margins=16),
                   card(label('О мероприятии', 'h3'), self.detail_description, margins=16),
                   card(label('Билеты', 'h3'), self.detail_tickets, self.ticket_table, margins=16),
                   card(label('Рейтинг и отзывы', 'h3'), self.detail_review_summary, self.review_histogram,
                        self.detail_reviews, reviews_nav, margins=16),
                   card(label('Источник данных', 'h3'), self.detail_source, self.source_button, margins=16), spacing=14)
        self.detail_price = label('', 'h2')
        self.ticket_stock_text = label('', 'small')
        self.ticket_stock_bar = QProgressBar(); self.ticket_stock_bar.setAccessibleName('Доступный остаток билетов с учётом резерва')
        self.ticket_stock_bar.setTextVisible(False); self.ticket_stock_bar.hide()
        self.detail_weather = label(''); self.detail_map = label('')
        self.map_image = PosterLabel(); self.map_image.setObjectName('event_map'); self.map_image.setAccessibleName('Карта площадки')
        self.map_load_button = button('Загрузить карту', self.load_event_map, 'secondary')
        self.map_button = button('Открыть карту в браузере', self.open_event_map, 'secondary')
        right = col(card(self.detail_price, self.ticket_stock_bar, self.ticket_stock_text, margins=16),
                    card(label('Погода на дату мероприятия', 'h3'), self.detail_weather, margins=16),
                    card(label('Как добраться', 'h3'), self.detail_map, self.map_image, self.map_load_button,
                         self.map_button, label('© OpenStreetMap contributors', 'small'), margins=16), spacing=14)
        l.addWidget(TwoCol(left, right, right_w=330, breakpoint=880)); l.addStretch(1)
        return w

    def open_event(self, event_id):
        if event_id is None: return
        if self.detail_task: self.detail_task.cancel()
        if self.related_task: self.related_task.cancel()
        if self.review_task: self.review_task.cancel()
        if self.weather_task: self.weather_task.cancel()
        if self.poster_task: self.poster_task.cancel()
        if self.map_task: self.map_task.cancel()
        if not self.show_page(self.detail_page): return
        self.current_event_id = event_id
        self.poster_url = self.event_map_url = self.event_source_url = self.map_tile_data = None
        self.map_image.clear_image('Карта не загружена'); self.map_load_button.setEnabled(False)
        self.poster.clear_image('Афиша не загружена')
        self.poster_button.setEnabled(False); self.map_button.setEnabled(False); self.source_button.setEnabled(False)
        self.detail_map.setText('Загрузка…'); self.detail_review_summary.clear(); self.review_histogram.hide()
        self.review_page = 1; self.review_pages = 0; self.review_page_label.clear()
        self.review_prev.setEnabled(False); self.review_next.setEnabled(False)
        self.detail_title.setText('Загрузка…'); self.detail_text.clear(); self.detail_description.clear(); self.detail_source.clear(); self.detail_price.clear()
        self.event_banner.title = ''; self.event_banner.cid = None; self.event_banner.cname = ''; self.event_banner.starts_at = None; self.event_banner.update()
        self.ticket_stock_text.clear(); self.ticket_stock_bar.hide()
        self.detail_tickets.setText('Загрузка…'); self.detail_tickets.show(); self.ticket_table.hide()
        self.detail_reviews.setText('Загрузка…'); self.detail_weather.setText('Загрузка…')
        api = self.api
        def failed(problem):
            self.detail_title.setText('Мероприятие не найдено' if problem.status == 404 else 'Не удалось загрузить мероприятие')
            self.detail_tickets.setText('Нет данных'); self.detail_reviews.setText('Нет данных')
            self.detail_weather.setText('Нет данных'); self.detail_map.setText('Нет данных')
        self.detail_task = self.run_async(lambda: api.request('GET', f'/events/{event_id}'), self.render_detail,
                                          failure=failed)

    def render_detail(self, data):
        zone = next((c.get('timezone') for c in self.dictionaries.get('cities', []) if c['id'] == data.get('city_id')), None)
        self.review_zone = zone
        self.detail_title.setText(data.get('title') or 'Без названия')
        info, description, source_text = event_detail_sections(data, zone)
        self.detail_text.setText(info); self.detail_description.setText(description); self.detail_source.setText(source_text)
        self.detail_price.setText(price(data.get('price_min'), data.get('price_max')))
        self.event_banner.title = str(data.get('title') or ''); self.event_banner.cid = data.get('category_id')
        self.event_banner.cname = str(data.get('category_name') or ''); self.event_banner.starts_at = None
        self.event_banner.update()
        self.detail_review_summary.setText(reviews_summary(data.get('reviews')))
        summary = data.get('reviews') if isinstance(data.get('reviews'), dict) else {}
        distribution = summary.get('distribution')
        values = [distribution.get(str(n)) for n in range(1, 6)] if isinstance(distribution, dict) else []
        show_histogram = len(values) == 5 and all(type(v) is int and v >= 0 for v in values)
        self.review_histogram.setVisible(show_histogram)
        if show_histogram:
            maximum = min(2147483647, max(1, sum(values)))
            for stars, bar in self.review_bars.items():
                bar.setRange(0, maximum); bar.setValue(min(maximum, distribution[str(stars)]))
        venue = data.get('venue') if isinstance(data.get('venue'), dict) else {}
        source = data.get('source') if isinstance(data.get('source'), dict) else {}
        self.poster_url = external_https(data.get('image_url'))
        self.event_source_url = external_https(source.get('url') or data.get('source_url'))
        self.event_map_url = map_url(venue.get('latitude'), venue.get('longitude'))
        self.map_tile_data = map_tile(venue.get('latitude'), venue.get('longitude'))
        self.poster_button.setEnabled(bool(self.poster_url)); self.source_button.setEnabled(bool(self.event_source_url))
        self.map_button.setEnabled(bool(self.event_map_url)); self.map_load_button.setEnabled(bool(self.map_tile_data))
        self.map_image.clear_image('Карта не загружена' if self.map_tile_data else 'Карта недоступна без координат площадки')
        self.poster.clear_image('Афиша не загружена' if self.poster_url else 'Афиша отсутствует или адрес недопустим')
        self.detail_map.setText('Координаты площадки: {}, {}'.format(venue.get('latitude'), venue.get('longitude'))
                                if self.event_map_url else 'Координаты площадки не указаны.')
        event_id = data['id']; api = self.api
        def related():
            result = []
            for suffix in ('ticket-types', 'reviews'):
                try:
                    result.append(api.request('GET', f'/events/{event_id}/{suffix}'))
                except Problem as problem:
                    result.append(problem)
            return result
        def loaded(results):
            tickets, reviews = results
            def unavailable(problem):
                text = 'Не удалось загрузить. Обновите мероприятие.'
                if problem.request_id: text += ' Номер запроса: ' + problem.request_id
                return text
            self.detail_tickets.setText(unavailable(tickets) if isinstance(tickets, Problem) else ticket_details(tickets))
            self.render_ticket_table(None if isinstance(tickets, Problem) else ticket_rows(tickets))
            stock = None if isinstance(tickets, Problem) else ticket_stock(tickets)
            if stock is None:
                self.ticket_stock_text.setText('Общий остаток неизвестен.'); self.ticket_stock_bar.hide()
            else:
                available, total = stock
                self.ticket_stock_text.setText(f'Доступно {available} из {total} билетов активных типов (с учётом резерва).')
                self.ticket_stock_bar.setRange(0, max(1, min(total, 2147483647)))
                self.ticket_stock_bar.setValue(min(available, self.ticket_stock_bar.maximum()))
                self.ticket_stock_bar.show()
            if isinstance(reviews, Problem):
                self.detail_reviews.setText(unavailable(reviews))
            else:
                self.render_reviews(reviews)
        self.related_task = self.run_async(related, loaded, message='Загрузка билетов и отзывов…')
        def weather_failed(problem):
            text = 'Прогноз недоступен. Обновите мероприятие.'
            if problem.request_id: text += ' Номер запроса: ' + problem.request_id
            self.detail_weather.setText(text)
        self.weather_task = self.run_async(
            lambda: api.request('GET', f'/events/{event_id}/weather'),
            lambda result: self.detail_weather.setText(weather_details(result, zone)),
            failure=weather_failed, message='Загрузка прогноза…')

    def render_ticket_table(self, rows):
        while self.ticket_table_layout.count():
            item = self.ticket_table_layout.takeAt(0)
            if item.widget(): item.widget().deleteLater()
        if not rows:
            self.ticket_table.hide(); self.detail_tickets.show(); return
        for column, text in enumerate(('Тип билета', 'Цена', 'Осталось', 'Статус')):
            self.ticket_table_layout.addWidget(label(text, 'small'), 0, column)
        for row_no, values in enumerate(rows, 1):
            for column, value in enumerate(values):
                cell = label(str(value)); policy = cell.sizePolicy()
                policy.setHorizontalPolicy(QSizePolicy.Ignored); policy.setHeightForWidth(True); cell.setSizePolicy(policy)
                self.ticket_table_layout.addWidget(cell, row_no, column)
        self.ticket_table.setAccessibleDescription(self.detail_tickets.text())
        self.detail_tickets.hide(); self.ticket_table.show()

    def render_reviews(self, data):
        self.detail_reviews.setText(review_details(data, self.review_zone))
        self.review_page = data.get('page', 1) if isinstance(data, dict) else 1
        self.review_pages = data.get('pages', 0) if isinstance(data, dict) else 0
        self.review_page_label.setText(pagination_text(self.review_page, self.review_pages))
        self.review_prev.setEnabled(self.review_page > 1)
        self.review_next.setEnabled(self.review_page < self.review_pages)

    def load_reviews(self, page):
        if not self.api or not self.current_event_id or page < 1 or page > self.review_pages: return
        if self.review_task: self.review_task.cancel()
        self.detail_reviews.setText('Загрузка отзывов…')
        self.review_prev.setEnabled(False); self.review_next.setEnabled(False)
        api, event_id = self.api, self.current_event_id
        def failed(problem):
            text = 'Не удалось загрузить отзывы. Обновите мероприятие.'
            if problem.request_id: text += ' Номер запроса: ' + problem.request_id
            self.detail_reviews.setText(text)
            self.review_prev.setEnabled(self.review_page > 1); self.review_next.setEnabled(self.review_page < self.review_pages)
        self.review_task = self.run_async(lambda: api.request('GET', f'/events/{event_id}/reviews', params={'page': page}),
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
