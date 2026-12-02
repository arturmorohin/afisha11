"""Живые адаптеры представлений UX-прототипа.

Классы наследуют реальные Screen-классы прототипа; build повторяет их структуру,
но подключает обработчики Window. Ни MockDB, ни маршрутизатор прототипа в
рабочем пути не используются. API/сессия принадлежат контроллеру.
"""
from types import SimpleNamespace
from decimal import Decimal, InvalidOperation
import re

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFormLayout, QFrame, QHBoxLayout,
                               QProgressBar, QScrollArea, QSizePolicy, QStackedWidget, QTableWidget, QWidget)

from ux.prototype.app.screens.auth import LoginScreen, RegisterScreen, TwoFactorScreen, PasswordChangeScreen, center
from ux.prototype.app.screens.catalog import EventsScreen, EventDetailsScreen
from ux.prototype.app.screens.common import TwoCol
from ux.prototype.app.widgets.table import Col, DataTable
from ux.prototype.app.widgets.basic import STRETCH, CardGrid, Field, FlowLayout, Poster, PageBar, StrengthBar, btn, card, col, lbl, note, row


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
        c.reg_confirm = edit('register_confirm', True); c.reg_confirm_error = label('', 'error')
        confirm = api_field('Повтор пароля *', c.reg_confirm, c.reg_confirm_error)
        submit = button('Создать аккаунт', c.submit_register); submit.setMinimumHeight(38); submit.setObjectName('btn_create')
        to_login = button('Уже есть аккаунт? Войти', c.show_login, 'link'); to_login.setObjectName('btn_to_login')
        form = card(*fields, strength, confirm, submit, row(STRETCH, to_login, STRETCH), spacing=10, margins=24)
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
        c.confirm_password = edit('confirm_password', True); c.confirm_password_error = label('', 'error')
        c.current_password_error = label('', 'error'); c.new_password_error = label('', 'error')
        current = api_field('Текущий пароль', c.current_password, c.current_password_error)
        new = api_field('Новый пароль', c.new_password, c.new_password_error,
                        'Минимум 8 символов, заглавные и строчные буквы, цифра')
        strength = StrengthBar(); c.new_password.textChanged.connect(strength.set_password)
        confirm = api_field('Повтор пароля', c.confirm_password, c.confirm_password_error)
        save = button('Сохранить пароль', c.submit_password); save.setMinimumHeight(38); save.setObjectName('btn_save_password')
        form = card(note('Для продолжения необходимо сменить временный пароль.', 'warning'),
                    current, new, strength, confirm, row(save, STRETCH), spacing=10, margins=24)
        self.outer.addWidget(col(lbl('АФИША 11', 'brand', align=Qt.AlignCenter),
                                 lbl('Смена пароля', 'h2', align=Qt.AlignCenter), 8, form, spacing=4))
        self.outer.addStretch(1); self.bind('password_change.save', save)


class LivePageBar(PageBar):
    """PageBar прототипа с числом страниц и размером из ответа API."""
    def __init__(self):
        self.api_pages = 0
        self.confirmed = (0, 0, 1, None)
        super().__init__(total=0, page_size=1)

    @property
    def pages(self):
        return max(1, self.api_pages)

    def set_data(self, total, pages, page, page_size=None):
        self.confirmed = (total, pages, page, page_size)
        self._apply_confirmed()

    def _apply_confirmed(self):
        self.total, self.api_pages, self.page, size = self.confirmed
        self.size = size if type(size) is int and size > 0 else 0
        self._build()

    def _build(self):
        while self.lay.count():
            item = self.lay.takeAt(0)
            if item.widget(): item.widget().deleteLater()
        text = 'Нет страниц' if not self.api_pages else f'Страница {self.page} из {self.api_pages}'
        if self.size and self.total:
            start = (self.page - 1) * self.size + 1
            text += f' · Показано {start}–{min(self.total, self.page * self.size)} из {self.total}'
        self.page_label = lbl(text, 'small'); self.lay.addWidget(self.page_label); self.lay.addStretch(1)
        self.prev = btn('← Назад', 'secondary', on=lambda: self.go(self.page - 1))
        self.prev.setEnabled(self.api_pages > 0 and self.page > 1); self.lay.addWidget(self.prev)
        if self.api_pages > 1:
            shown = sorted(p for p in {1, self.api_pages, self.page - 1, self.page, self.page + 1} if 1 <= p <= self.api_pages)
            last = 0
            for page in shown:
                if page - last > 1: self.lay.addWidget(lbl('…', 'muted'))
                b = btn(str(page), 'chip', checkable=True, checked=page == self.page, on=lambda page=page: self.go(page))
                b.setFixedWidth(36); self.lay.addWidget(b); last = page
        self.next = btn('Вперёд →', 'secondary', on=lambda: self.go(self.page + 1))
        self.next.setEnabled(self.api_pages > 0 and self.page < self.api_pages); self.lay.addWidget(self.next)


def numeric_table_key(text):
    """Числа, отформатированные для экрана, сортируются численно, не по строкам."""
    match = re.match(r'^\d+(?:\.\d+)?', str(text))
    if match:
        try: return (False, Decimal(match.group()))
        except InvalidOperation: pass
    return (True, Decimal(0))


class TicketTable(DataTable):
    """DataTable F07: перенос длинных ячеек и прокрутка вместо обрезания.

    Данные и готовые строки поступают из API; прототипный экспорт отключён,
    поскольку он не защищён от формул CSV. Сортировка остаётся локальной.
    """
    def __init__(self):
        super().__init__([Col('name', 'Тип билета', 0), Col('price', 'Цена', 110, 'r', sort=numeric_table_key),
                          Col('left', 'Осталось', 100, 'r', sort=numeric_table_key), Col('state', 'Статус', 150)],
                         multi_sort=False, min_stretch=190)
        self.setWordWrap(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setContextMenuPolicy(Qt.NoContextMenu)
        self.horizontalHeader().sectionResized.connect(self.schedule_reflow)

    def set_ticket_rows(self, rows):
        self.set_rows([dict(zip(('name', 'price', 'left', 'state'), values)) for values in rows])
        self.schedule_reflow()

    def _render(self):
        super()._render()
        self.schedule_reflow()

    def schedule_reflow(self, *_):
        if getattr(self, '_reflow_pending', False): return
        self._reflow_pending = True
        QTimer.singleShot(0, self.reflow)

    def reflow(self):
        self._reflow_pending = False
        self.resizeRowsToContents()
        height = self.horizontalHeader().height() + sum(self.rowHeight(i) for i in range(self.rowCount())) + 4
        if self.horizontalScrollBar().maximum() > 0:
            height += self.horizontalScrollBar().sizeHint().height()
        self.setFixedHeight(min(720, max(80, height)))


class LiveEventsScreen(EventsScreen):
    """Адаптация EventsScreen.build к контроллеру и данным API.

    Сохранены порядок и композиция секций прототипа; только модель/действия
    заменены на Window, а гибкая компоновка защищает длинные подписи.
    """
    def __init__(self, controller):
        super().__init__(live_context(controller))

    def build(self):
        from .window import button, edit, label
        c = self.ctx.controller
        l = self.outer; l.setContentsMargins(0, 0, 0, 0); l.setSpacing(14)
        # EventsScreen.build: Screen.header, группа режима и действие справа.
        c.catalog_view = QComboBox(self); c.catalog_view.setAccessibleName('Вид каталога')
        c.catalog_view.addItems(['Карточки', 'Таблица']); c.catalog_view.hide()
        cards_button = button('Карточки', lambda: c.catalog_view.setCurrentIndex(0), 'chip')
        table_button = button('Таблица', lambda: c.catalog_view.setCurrentIndex(1), 'chip')
        for control in (cards_button, table_button): control.setCheckable(True)
        def sync_view(index):
            cards_button.setChecked(index == 0); table_button.setChecked(index == 1)
        c.catalog_view.currentIndexChanged.connect(sync_view); sync_view(0)
        save_toggle = button('Сохранить фильтр', lambda: c.filter_save_panel.setVisible(not c.filter_save_panel.isVisible()), 'secondary')
        self.header('Каталог мероприятий', '', row(cards_button, table_button, spacing=4), save_toggle)
        self.bind('events.save_filter', save_toggle)

        c.search = edit('search'); c.search.setPlaceholderText('Название, площадка или категория (Ctrl+F)')
        c.search.setMinimumWidth(200)
        filters_box = QWidget(); grid = FlowLayout(filters_box, margin=0, hspacing=8, vspacing=8)
        grid.addWidget(c.search); c.filters = {}
        for key, title in [('category_id','Категория'),('city_id','Город'),('interest_id','Интерес')]:
            combo = QComboBox(); combo.setObjectName(key); combo.setAccessibleName(title)
            combo.addItem({'category_id':'Все категории','city_id':'Все города','interest_id':'Любой интерес'}[key], None)
            combo.setMinimumWidth(140); c.filters[key] = combo; grid.addWidget(combo)
        filters_extra = QWidget(); grid2 = FlowLayout(filters_extra, margin=0, hspacing=8, vspacing=8)
        c.filter_edits = {}; c.filter_errors = {}
        for key, title in [('date_from','Дата с'),('date_to','Дата по'),('price_min','Цена от'),('price_max','Цена до'),('age_max','Возраст до')]:
            field = edit(key); field.setMinimumWidth(130); error = label('', 'error')
            if key.startswith('date_'): field.setPlaceholderText('ГГГГ-ММ-ДД')
            grid2.addWidget(api_field(title, field, error)); c.filter_edits[key] = field; c.filter_errors[key] = error
        tools = QWidget(); toolrow = FlowLayout(tools, margin=0, hspacing=8, vspacing=8)
        c.has_tickets = QCheckBox('Только с билетами'); toolrow.addWidget(c.has_tickets)
        c.sort = QComboBox(); c.sort.setAccessibleName('Сортировка')
        for title, value in [('По дате','start_at'),('По названию','title'),('По цене','price_min'),('По рейтингу','-rating_avg')]: c.sort.addItem(title,value)
        toolrow.addWidget(label('Сортировка', 'small')); toolrow.addWidget(c.sort)
        c.saved_filters = QComboBox(); c.saved_filters.setAccessibleName('Сохранённые фильтры')
        c.saved_filters.addItem('Мои фильтры', None); toolrow.addWidget(c.saved_filters)
        toolrow.addWidget(button('Применить', c.apply_filter, 'secondary'))
        toolrow.addWidget(button('Сбросить', c.reset_filters, 'ghost'))
        c.filter_save_panel = QWidget(); save_row = FlowLayout(c.filter_save_panel, margin=0, hspacing=8, vspacing=8)
        c.saved_name = edit('saved_filter_name'); c.saved_name.setPlaceholderText('Название фильтра'); c.saved_name.setMaxLength(80)
        save_row.addWidget(c.saved_name); save_row.addWidget(button('Сохранить', c.save_filter, 'secondary'))
        save_row.addWidget(button('Удалить фильтр', c.delete_filter, 'ghost')); c.filter_save_panel.hide()
        l.addWidget(card(filters_box, filters_extra, tools, c.filter_save_panel, spacing=10, margins=14))

        c.search_timer = QTimer(self); c.search_timer.setSingleShot(True); c.search_timer.setInterval(300)
        c.search_timer.timeout.connect(lambda: c.load_events(1, focus_errors=False) if c.stack.currentWidget() is c.catalog_page and c.api else None)
        c.search.textEdited.connect(lambda _: c.search_timer.start())
        for field in c.filter_edits.values(): field.textEdited.connect(lambda _: c.search_timer.start())
        for combo in c.filters.values(): combo.activated.connect(lambda _: c.search_timer.start())
        c.has_tickets.clicked.connect(lambda _: c.search_timer.start())
        c.search.returnPressed.connect(lambda: c.load_events(1))
        c.sort.activated.connect(c.catalog_sort_changed)
        c.export_button = button('Экспорт в CSV', c.export_selected_events, 'secondary')
        c.export_button.setEnabled(False); c.export_button.hide(); l.addWidget(c.export_button, 0, Qt.AlignLeft)
        c.result_info = label('', 'muted'); l.addWidget(c.result_info)
        scroll = QScrollArea(); scroll.setFrameShape(QFrame.NoFrame); scroll.setWidgetResizable(True)
        c.results = QWidget()
        result_policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred); result_policy.setHeightForWidth(True)
        c.results.setSizePolicy(result_policy); c.result_layout = CardGrid(c.results, min_w=240, gap=14, max_cols=3)
        scroll.setWidget(c.results); scroll.setMinimumHeight(300)
        c.event_table = QTableWidget(0, 5); c.event_table.setAccessibleName('Таблица мероприятий')
        c.event_table.setHorizontalHeaderLabels(['Мероприятие', 'Дата', 'Город', 'Цена', 'Рейтинг'])
        c.event_table.setWordWrap(True)
        c.event_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        c.event_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        c.event_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        c.event_table.horizontalHeader().setSectionsMovable(True)
        c.event_table.horizontalHeader().sectionResized.connect(lambda *_: c.event_table.resizeRowsToContents())
        c.event_table.horizontalHeader().sectionClicked.connect(c.sort_event_column)
        c.event_table.cellActivated.connect(c.open_event_row)
        c.result_views = QStackedWidget(); c.result_views.addWidget(scroll); c.result_views.addWidget(c.event_table)
        c.catalog_view.currentIndexChanged.connect(c.result_views.setCurrentIndex)
        c.catalog_view.currentIndexChanged.connect(lambda index: c.export_button.setVisible(index == 1))
        c.catalog_view.currentIndexChanged.connect(lambda index: c.export_button.setEnabled(index == 1 and c.results_current))
        l.addWidget(c.result_views, 1)
        c.pager = LivePageBar(); c.pager.page_changed.connect(c.load_events); l.addWidget(c.pager)



class LiveEventDetailsScreen(EventDetailsScreen):
    """Адаптация EventDetailsScreen.build к контроллеру и данным API.

    Сохранены порядок и композиция секций прототипа; только модель/действия
    заменены на Window, а гибкая компоновка защищает длинные подписи.
    """
    def __init__(self, controller):
        super().__init__(live_context(controller))

    def build(self):
        from .window import (button, edit, label, PosterLabel)
        c = self.ctx.controller
        l = self.outer; l.setContentsMargins(0, 0, 0, 0); l.setSpacing(14)
        header = QWidget(); head = FlowLayout(header, margin=0, hspacing=8, vspacing=8)
        back = button('← К каталогу', lambda: c.show_page(c.catalog_page), 'link')
        head.addWidget(back); self.bind('event_details.breadcrumb', back)
        head.addWidget(button('Обновить мероприятие', lambda: c.open_event(c.current_event_id), 'secondary'))
        l.addWidget(header)
        # F07: основная информация слева, остаток/погода/карта справа.
        c.event_banner = Poster('', None, '', None, h=200, radius=12)
        c.poster = PosterLabel(); c.poster_button = button('Загрузить афишу', c.load_poster, 'secondary')
        c.detail_title = label('', 'h1')
        c.detail_text = label(''); c.detail_text.setObjectName('event_detail'); c.detail_text.hide()
        # EventDetailsScreen: пары «подпись — значение» в карточке сведений.
        c.detail_info_values = []
        info_rows = []
        for caption in ('Когда', 'Где', 'Цена', 'Возраст', 'Категория', 'Организатор',
                        'Интересы', 'Рейтинг', 'Билеты', 'Статус', 'Покупка'):
            name = label(caption, 'small'); name.setFixedWidth(90)
            value = label(''); policy = value.sizePolicy(); policy.setHorizontalPolicy(QSizePolicy.Ignored)
            policy.setHeightForWidth(True); value.setSizePolicy(policy)
            c.detail_info_values.append(value); info_rows.append(row(name, (value, 1), spacing=12))
        c.detail_info = col(*info_rows, spacing=8)

        c.detail_cancelled_note = note('Мероприятие отменено.', 'error', 'Мероприятие отменено')
        c.detail_draft_note = note('Это мероприятие ещё не опубликовано.', 'warning', 'Черновик')
        c.detail_cancelled_note.hide(); c.detail_draft_note.hide()
        c.detail_description = label(''); c.detail_source = label('', 'small')
        c.source_button = button('Открыть источник в браузере', c.open_event_source, 'secondary')
        c.detail_tickets = label('')
        c.ticket_table = TicketTable(); c.ticket_table.setAccessibleName('Типы билетов')
        c.ticket_table.hide()
        c.detail_review_summary = label('')
        c.review_histogram = QWidget(); histogram = QFormLayout(c.review_histogram); c.review_bars = {}
        for stars in range(5, 0, -1):
            bar = QProgressBar(); bar.setAccessibleName(f'{stars} звёзд: количество оценок')
            bar.setFormat('%v'); histogram.addRow(f'{stars} ★', bar); c.review_bars[stars] = bar
        c.review_histogram.hide(); c.detail_reviews = label('')
        reviews_nav = QWidget(); nav = FlowLayout(reviews_nav, margin=0, hspacing=8, vspacing=8)
        c.review_prev = button('← Предыдущие отзывы', lambda: c.load_reviews(c.review_page - 1), 'secondary')
        c.review_next = button('Следующие отзывы →', lambda: c.load_reviews(c.review_page + 1), 'secondary')
        c.review_page_label = label(''); nav.addWidget(c.review_prev); nav.addWidget(c.review_page_label); nav.addWidget(c.review_next)
        left = col(c.event_banner, c.poster, c.poster_button, c.detail_title,
                   c.detail_cancelled_note, c.detail_draft_note, card(c.detail_info, c.detail_text, margins=16),
                   card(label('О мероприятии', 'h3'), c.detail_description, margins=16),
                   card(label('Билеты', 'h3'), c.detail_tickets, c.ticket_table, margins=16),
                   card(label('Рейтинг и отзывы', 'h3'), c.detail_review_summary, c.review_histogram,
                        c.detail_reviews, reviews_nav, margins=16),
                   card(label('Источник данных', 'h3'), c.detail_source, c.source_button, margins=16), spacing=14)
        c.detail_price = label('', 'h2')
        c.ticket_stock_text = label('', 'small')
        c.ticket_stock_bar = QProgressBar(); c.ticket_stock_bar.setAccessibleName('Доступный остаток билетов с учётом резерва')
        c.ticket_stock_bar.setTextVisible(False); c.ticket_stock_bar.hide()
        c.detail_weather = label(''); c.detail_map = label('')
        c.map_image = PosterLabel(); c.map_image.setObjectName('event_map'); c.map_image.setAccessibleName('Карта площадки')
        c.map_load_button = button('Загрузить карту', c.load_event_map, 'secondary')
        c.map_button = button('Открыть карту в браузере', c.open_event_map, 'secondary')
        right = col(card(c.detail_price, c.ticket_stock_bar, c.ticket_stock_text, margins=16),
                    card(label('Погода на дату мероприятия', 'h3'), c.detail_weather, margins=16),
                    card(label('Как добраться', 'h3'), c.detail_map, c.map_image, c.map_load_button,
                         c.map_button, label('© OpenStreetMap contributors', 'small'), margins=16), spacing=14)
        l.addWidget(TwoCol(left, right, right_w=330, breakpoint=880)); l.addStretch(1)
