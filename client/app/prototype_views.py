"""Адаптеры клиентских представлений прототипа.

F01–F04 используют исходный build, заменяя обработчики и mock-части.
F06/F07 пока содержат параллельные build и требуют дальнейшего переноса.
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


class FieldFeedback:
    """Контроллер пишет ошибки в штатное поле прототипа без второй строки."""
    def __init__(self, field):
        self.field = field
        self.value = ''

    def setText(self, value):
        self.value = value
        if value: self.field.set_error(value)
        else: self.field.clear_error()

    def text(self): return self.value
    def clear(self): self.setText('')


def auth_context(controller):
    return SimpleNamespace(live=True, controller=controller,
                           session=SimpleNamespace(user=None, pending_user=None), db=None, router=None)


class LiveLoginScreen(LoginScreen):
    def __init__(self, controller):
        super().__init__(auth_context(controller))
        controller.login_name, controller.login_password = self.login_edit, self.pass_edit
        self.login_edit.setAccessibleName('Логин или e-mail')
        self.pass_edit.setAccessibleName('Пароль')
        controller.login_name_error, controller.login_password_error = FieldFeedback(self.f_login), FieldFeedback(self.f_pass)

    def on_submit(self): self.ctx.controller.submit_login()
    def on_guest(self): self.ctx.controller.show_catalog()
    def go(self, rid, **params):
        if rid == 'register': self.ctx.controller.show_register()


class LiveRegisterScreen(RegisterScreen):
    def __init__(self, controller):
        super().__init__(auth_context(controller))
        controller.reg_inputs = {name: (widget, FieldFeedback(field)) for name, widget, field in (
            ('login', self.e_login, self.f_login), ('email', self.e_email, self.f_email),
            ('full_name', self.e_name, self.f_name), ('password', self.e_pw, self.f_pw))}
        for widget, name in ((self.e_login, 'Регистрация: логин'), (self.e_email, 'Регистрация: e-mail'),
                             (self.e_name, 'Регистрация: имя и фамилия'), (self.e_pw, 'Регистрация: пароль'),
                             (self.e_pw2, 'Регистрация: повтор пароля')):
            widget.setAccessibleName(name)
        controller.reg_password, controller.reg_confirm = self.e_pw, self.e_pw2
        controller.reg_confirm_error = FieldFeedback(self.f_pw2)
        controller.reg_city, controller.reg_agree, controller.reg_agree_error = self.e_city, self.agree, self.err

    def on_submit(self): self.ctx.controller.submit_register()
    def go(self, rid, **params):
        if rid == 'login': self.ctx.controller.show_login()


class LiveTwoFactorScreen(TwoFactorScreen):
    def __init__(self, controller):
        super().__init__(auth_context(controller))
        controller.code_input, controller.code_error = self.code, FieldFeedback(self.f_code)
        self.code.setAccessibleName('Код двухфакторной проверки')

    def on_submit(self): self.ctx.controller.submit_code()
    def go(self, rid, **params):
        if rid == 'login':
            self.ctx.controller.challenge = ''
            self.ctx.controller.show_login()


class LivePasswordChangeScreen(PasswordChangeScreen):
    def __init__(self, controller):
        super().__init__(auth_context(controller), {'forced': True})
        controller.current_password, controller.new_password, controller.confirm_password = self.cur, self.new, self.rep
        for widget, name in ((self.cur, 'Текущий пароль'), (self.new, 'Новый пароль'), (self.rep, 'Повтор нового пароля')):
            widget.setAccessibleName(name)
        controller.current_password_error, controller.new_password_error, controller.confirm_password_error = (
            FieldFeedback(self.f_cur), FieldFeedback(self.f_new), FieldFeedback(self.f_rep))

    def on_save(self): self.ctx.controller.submit_password()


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
    """Исходный EventsScreen.build/render; операции принадлежат контроллеру."""
    def __init__(self, controller):
        from .catalog_adapter import CatalogData
        ctx = SimpleNamespace(live=True, controller=controller, session=controller.shell_context.session,
                              db=CatalogData(controller), router=controller.shell_context.router, shell=controller.shell)
        self.results = []
        super().__init__(ctx)
        self.search.setAccessibleName('Поиск мероприятий')
        self.f_cat.setAccessibleName('Категория'); self.f_city.setAccessibleName('Город')
        self.f_int.setAccessibleName('Интерес'); self.f_age.setAccessibleName('Возраст')
        self.f_sort.setAccessibleName('Сортировка')
        self.f_from.setAccessibleName('Дата с'); self.f_to.setAccessibleName('Дата по')
        self.f_pfrom.setAccessibleName('Цена от'); self.f_pto.setAccessibleName('Цена до')
        controller.search = self.search
        controller.filters = {'city_id': self.f_city, 'category_id': self.f_cat, 'interest_id': self.f_int}
        controller.has_tickets, controller.sort, controller.saved_filters = self.f_free, self.f_sort, self.saved
        controller.pager, controller.result_info, controller.search_timer = self.pager, self.result_info, self.timer
        self.f_sort.currentIndexChanged.connect(lambda _: setattr(controller, 'table_sort', []))

    def saved_list(self): return []
    def apply(self, reset=False):
        c = self.ctx.controller
        if getattr(c, 'catalog_page', None) is self and c.api:
            c.load_events(1 if reset else self.pager.page, focus_errors=False)
    def on_page(self, page): self.ctx.controller.load_events(page)
    def save_filter(self): self.ctx.controller.open_save_filter_dialog()
    def use_saved(self, idx): self.ctx.controller.apply_filter()
    def reset(self): self.ctx.controller.reset_filters()
    def go(self, rid, **params): return self.ctx.router.go(rid, **params)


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
