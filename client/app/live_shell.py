"""Живая связка контроллера с настоящей оболочкой UX без MockDB."""
from types import SimpleNamespace
from PySide6.QtCore import QObject, Signal
from ux.prototype.app import navmap
from ux.prototype.app.router import Router


class LiveSession(QObject):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.user = None
        self.role = 'guest'
        self.lang = 'ru'
        self.theme = 'light'
        self.offline = False
        self.pending_user = None

    @property
    def is_auth(self): return self.user is not None

    @property
    def uid(self): return self.user.get('id') if self.user else None


class LiveRouter(Router):
    """История/крошки прототипа, переходы делегируются живому контроллеру."""
    def __init__(self, session, controller):
        super().__init__(session)
        self.controller = controller
        self.navigating_history = False
        self.current = ('events', {})

    def record(self, rid, params=None):
        params = dict(params or {})
        if not self.navigating_history and (self.pos < 0 or self.history[self.pos] != (rid, params)):
            self.history = self.history[:self.pos + 1] + [(rid, params)]
            self.pos = len(self.history) - 1
        self.current = (rid, params)

    def go(self, rid, **params):
        c = self.controller
        if rid == 'events':
            if 'q' in params: c.search.setText(str(params['q']))
            c.show_catalog()
        elif rid == 'event_details' and params.get('event_id') is not None: c.open_event(params['event_id'])
        elif rid == 'login': c.show_login()
        elif rid == 'register': c.show_register()
        else: return None  # будущие маршруты не имитируются
        return rid

    def _history_go(self, pos):
        if (not 0 <= pos < len(self.history) or self.controller.operations.closed
                or self.controller.operations.exclusive is not None):
            return False
        old = self.pos
        self.navigating_history = True
        try:
            self.pos = pos
            rid, params = self.history[pos]
            if self.go(rid, **params) is None:
                self.pos = old
                return False
            return True
        finally:
            self.navigating_history = False

    def back(self): return self._history_go(self.pos - 1)
    def forward(self): return self._history_go(self.pos + 1)
    def refresh(self): self.controller.refresh_current()


def context(controller):
    session = LiveSession()
    router = LiveRouter(session, controller)
    ctx = SimpleNamespace(live=True, controller=controller, session=session, router=router,
                          db=SimpleNamespace(settings={'toast_sec': 5}), hotkeys={})
    router.ctx = ctx
    return ctx
