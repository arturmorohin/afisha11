# -*- coding: utf-8 -*-
"""F36 Внешние API · F37 Кеш API · F38 Синхронизация · F39 Журнал аудита · F40 Журналы приложения"""
import csv
import os
from datetime import datetime, timedelta

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QProgressBar, QSpinBox

from .. import fmt, mock
from ..registry import page
from ..screen import Screen, clear_layout
from ..widgets.basic import (STRETCH, ChipGroup, Field, PageBar, Switch, badge, btn, card, col, empty_state, flow, hsep, http_badge, kpi, lbl,
                             line_edit, note, paginate, row, search_edit, status_text)
from ..widgets.dialogs import Dialog, ask, ask3
from ..widgets.table import Col, DataTable
from .admin import ACTION_BADGE
from .common import TwoCol, combo, date_filter, date_value
from .social import cell
from .wizards import out_dir

API_STATUS = {"ok": ("Работает", "success"), "error": ("Ошибка", "error"), "disabled": ("Отключён", "neutral")}
AUTH_HINT = {"Без ключа": "Ключ не требуется", "API-ключ": "Ключ передаётся в заголовке или параметре запроса", "User-Agent": "Идентифицирующий User-Agent обязателен"}


def host(url):
    return url.replace("https://", "").split("/")[0]


def human_kb(kb):
    return f"{kb:,}".replace(",", " ") + " КБ" if kb < 1024 else f"{kb / 1024:.1f} МБ"


# ================================================================ F36 Внешние API
@page("admin_api")
class ApiScreen(Screen):
    def build(self):
        db = self.db
        self.sel = getattr(self, "sel", None) or self.params.get("source_id") or db.api_sources[0]["id"]
        self.dirty = False
        self.header("Внешние API", "Источники данных афиши, площадок, геокодирования и погоды. Ключи хранятся в БД в зашифрованном виде (pgcrypto).")
        errors24 = len([x for x in db.api_log if x["status"] not in (200,) and x["ts"] >= mock.NOW - timedelta(days=1)])
        rows = []
        for s in db.api_sources:
            logs = [x for x in db.api_log if host(x["url"]) == host(s["url"])]
            last = logs[0] if logs else None
            okl = next((x for x in logs if x["status"] == 200 and not x["cached"]), None)      # время последнего успешного ответа
            rows.append(dict(id=s["id"], name=s["name"], status=s["status"], ms=okl["ms"] if okl else None, ttl=s["ttl"], rps=s["rps"],
                             auto=s["auto"], last=last["ts"] if last else None))
        t = DataTable([Col("name", "Источник", 0), Col("status", "Статус", 130, badge=lambda v: API_STATUS.get(v, (v, "neutral"))),
                       Col("ms", "Ответ, мс", 100, "r", fmt=lambda v: "—" if v is None else str(v)), Col("rps", "RPS", 60, "r"),
                       Col("ttl", "TTL, мин", 90, "r"), Col("auto", "Авто", 70, "c", fmt=lambda v: "да" if v else "нет"),
                       Col("last", "Последний запрос", 150, fmt=fmt.dt)], activate="click", multi_sort=False, min_stretch=170)
        t.set_rows(rows)
        t.row_activated.connect(lambda r: self.select(r["id"]))
        self.table = t
        self.add(row((kpi("Источников", len(db.api_sources), f"включено: {len([s for s in db.api_sources if s['enabled']])}", icon="cloud"), 1),
                     (kpi("Ошибок за 24 ч", errors24, "ответы 4xx/5xx и таймауты", icon="error", kind="error" if errors24 else None), 1),
                     (kpi("Запросов в журнале", len(db.api_log), "по всем источникам", icon="list"), 1), spacing=12))
        self.add(t, lbl("Выберите источник в таблице, чтобы изменить настройки.", "small"))
        self.add(self.details(db.api_source(self.sel)))
        self.stretch()

    def select(self, sid):
        if sid == self.sel:
            return

        def switch():
            self.dirty = False
            self.sel = sid
            self.rebuild()
        if self.dirty:
            ask3(self, "Сохранить изменения?", "Настройки источника изменены. Сохранить их перед переходом к другому источнику?",
                 on_save=lambda: (self.save(), switch()), on_discard=switch)
        else:
            switch()

    # ---- карточка источника
    def details(self, s):
        db = self.db
        self.src = s
        dirty = self.mark_dirty
        self.e_timeout, self.e_retries, self.e_rps, self.e_ttl, self.e_interval = QSpinBox(), QSpinBox(), QSpinBox(), QSpinBox(), QSpinBox()
        for sp, lo, hi, val, name in ((self.e_timeout, 1, 60, s["timeout"], "timeout"), (self.e_retries, 0, 10, s["retries"], "retries"),
                                      (self.e_rps, 1, 50, s["rps"], "rps"), (self.e_ttl, 1, 43200, s["ttl"], "ttl"),
                                      (self.e_interval, 0, 10080, s["interval"], "interval")):
            sp.setRange(lo, hi)
            sp.setValue(val)
            sp.setObjectName("api_" + name)
            sp.valueChanged.connect(lambda *_: dirty())
        self.sw_enabled = Switch(s["enabled"], on_change=lambda *_: dirty())
        self.sw_enabled.setObjectName("api_enabled")
        self.sw_auto = Switch(s["auto"], on_change=lambda *_: dirty())
        self.sw_auto.setObjectName("api_auto")
        url = line_edit("", text=s["url"], read_only=True)
        needs_key = s["auth"] in ("API-ключ", "User-Agent")
        self.e_key = line_edit("••••••••••••" if (s["auth"] == "API-ключ" and s["key"]) else ("Введите ключ" if s["auth"] == "API-ключ" else "Идентификатор клиента"),
                               text="" if s["auth"] == "API-ключ" else s["key"], password=s["auth"] == "API-ключ", max_len=120)
        self.e_key.setObjectName("api_key")
        self.e_key.textChanged.connect(lambda *_: dirty())

        def key_rule():
            if s["auth"] == "API-ключ" and self.sw_enabled.isChecked() and not (self.e_key.text().strip() or s["key"]):
                return "Для включения источника укажите API-ключ"
            if s["auth"] == "User-Agent" and len(self.e_key.text().strip()) < 5:
                return "User-Agent обязателен (например, afisha11-prototype/0.1)"
            return ""
        self.f_key = Field(f"{s['auth']}" if needs_key else "Аутентификация", self.e_key if needs_key else lbl("Ключ не требуется", "muted"),
                           hint=("Хранится зашифрованным; в интерфейсе не показывается. Введите новый, чтобы заменить." if s["auth"] == "API-ключ"
                                 else (AUTH_HINT[s["auth"]] if needs_key else "")), rule=key_rule if needs_key else None)
        test = btn("Проверить подключение", "secondary", icon="wifi_off" if self.s.offline else "cloud", on=self.test)
        test.setObjectName("btn_api_test")
        sync = btn("Синхронизировать сейчас", "secondary", icon="sync", on=lambda: self.go("admin_sync", source_id=s["id"], autorun=1), enabled=s["enabled"])
        sync.setObjectName("btn_api_sync")
        cache = btn("Открыть кеш источника", "link", on=lambda: self.go("admin_cache", source=s["cache_src"]))
        cache.setObjectName("btn_api_cache")
        self.b_save = btn("Сохранить", icon="save", on=self.save, shortcut_hint="Ctrl+S", enabled=False)
        self.b_save.setObjectName("btn_api_save")
        self.bind("admin_api.test", test)
        self.bind("admin_api.sync", sync)
        self.bind("admin_api.cache", cache)
        self.bind("admin_api.save", self.b_save)
        text, kind = API_STATUS.get(s["status"], (s["status"], "neutral"))
        form = card(row((lbl(s["name"], "h2"), 1), badge(text, kind), spacing=10),
                    Field("Адрес (endpoint)", url),
                    self.f_key,
                    row(Field("Таймаут, с", self.e_timeout), Field("Повторы при ошибке", self.e_retries), Field("Запросов в секунду", self.e_rps), spacing=12),
                    row(Field("TTL кеша, мин", self.e_ttl), Field("Интервал автосинхронизации, мин", self.e_interval), STRETCH, spacing=12),
                    row(lbl("Источник включён", None), self.sw_enabled, STRETCH, lbl("Автосинхронизация", None), self.sw_auto, spacing=10),
                    note(s["limit_note"], "info", "Ограничения источника"),
                    row((flow(test, sync, cache), 1), self.b_save, spacing=8), margins=18, spacing=12)
        logs = [x for x in db.api_log if host(x["url"]) == host(s["url"])][:8]
        lt = DataTable([Col("ts", "Время", 140, fmt=fmt.dt), Col("url", "Запрос", 0), Col("status", "Код", 80, "c", widget=lambda r: cell(http_badge(r["status"]), True), export=False),
                        Col("ms", "мс", 70, "r"), Col("cached", "Кеш", 70, "c", fmt=lambda v: "да" if v else "—")], multi_sort=False, min_stretch=170)
        lt.set_rows(logs)
        log_card = card(lbl("Последние запросы источника", "h3"), lt if logs else lbl("Запросов пока не было.", "muted"), margins=18, spacing=8)
        return col(form, log_card, spacing=14)

    def mark_dirty(self):
        s = self.src
        cur = dict(timeout=self.e_timeout.value(), retries=self.e_retries.value(), rps=self.e_rps.value(), ttl=self.e_ttl.value(),
                   interval=self.e_interval.value(), enabled=self.sw_enabled.isChecked(), auto=self.sw_auto.isChecked())
        changed = any(s[k] != v for k, v in cur.items()) or bool(self.e_key.text().strip() and self.e_key.text().strip() != s["key"])
        self.dirty = changed
        self.b_save.setEnabled(changed)

    def test(self):
        s = self.src
        res = self.db.test_api(s["id"], offline=self.s.offline)
        if res["ok"]:
            self.ctx.ok(f"{s['name']}: HTTP {res['code']}, {res['ms']} мс. {res['msg']}.", title="Подключение работает")
        else:
            self.ctx.err(f"{s['name']}: {res['msg']}" + (f" (HTTP {res['code']})" if res["code"] else ""), title="Проверка не пройдена")
        self.sel = s["id"]
        self.rebuild()

    def save(self):
        s = self.src
        if not self.dirty:
            self.ctx.info("Изменений нет.", timeout=2)
            return True
        if not self.ctx.need_online("Сохранение настроек источника"):
            return True
        if not self.f_key.check():
            self.e_key.setFocus()
            return True
        data = dict(timeout=self.e_timeout.value(), retries=self.e_retries.value(), rps=self.e_rps.value(), ttl=self.e_ttl.value(),
                    interval=self.e_interval.value(), enabled=self.sw_enabled.isChecked(), auto=self.sw_auto.isChecked())
        if self.e_key.text().strip():
            data["key"] = self.e_key.text().strip()
        self.db.save_api_source(s["id"], data, self.s.user)
        self.dirty = False
        self.ctx.ok(f"Настройки «{s['name']}» сохранены." + (" Ключ зашифрован." if "key" in data and s["auth"] == "API-ключ" else ""))
        self.rebuild()
        return True

    def guard_leave(self, proceed):
        if not self.dirty:
            return False

        def discard():
            self.dirty = False
            proceed()
        ask3(self, "Сохранить изменения?", "Настройки источника изменены. Сохранить их перед выходом?",
             on_save=lambda: (self.save(), None if self.dirty else proceed()), on_discard=discard)
        return True


# ================================================================ F37 Кеш API
CACHE_STATUS = [("all", "Все"), ("fresh", "Актуальные"), ("stale", "Устаревшие"), ("error", "Ошибки"), ("invalidated", "Инвалидированные")]


@page("admin_cache")
class CacheScreen(Screen):
    def build(self):
        db = self.db
        self.source_f = getattr(self, "source_f", None) or self.params.get("source", "all")
        self.status_f = getattr(self, "status_f", "all")
        refresh = btn("Обновить сейчас", "secondary", icon="refresh", on=self.cache_refresh, shortcut_hint="Ctrl+Shift+R")
        refresh.setObjectName("btn_cache_refresh")
        clear = btn("Очистить кеш", "danger", icon="delete", on=self.clear)
        clear.setObjectName("btn_cache_clear")
        self.bind("admin_cache.clear", clear)
        self.header("Кеш внешних API", "Ответы источников хранятся в таблице api_cache. Пока срок (TTL) не истёк, запросы к API не выполняются; "
                                       "при недоступности источника показываются устаревшие данные с пометкой.", refresh, clear)
        c = db.cache
        total_kb = sum(x["size_kb"] for x in c)
        self.add(row(*[(k, 1) for k in (kpi("Записей", len(c), "в кеше", icon="database"), kpi("Объём", human_kb(total_kb), "суммарно", icon="save"),
                                        kpi("Устарело", len([x for x in c if x["status"] in ("stale", "invalidated")]), "будут обновлены", icon="clock",
                                            kind="warning" if any(x["status"] in ("stale", "invalidated") for x in c) else None),
                                        kpi("Ошибки", len([x for x in c if x["status"] == "error"]), "последняя загрузка не удалась", icon="error",
                                            kind="error" if any(x["status"] == "error" for x in c) else None))], spacing=12))
        sources = sorted({x["source"] for x in c} | ({self.source_f} if self.source_f != "all" else set()))
        self.src_cb = combo([("all", "Все источники")] + [(s, s) for s in sources], self.source_f)
        self.src_cb.setObjectName("cache_source")
        self.chips = ChipGroup(CACHE_STATUS, multi=False, selected=[self.status_f])
        self.src_cb.currentIndexChanged.connect(lambda *_: self.filter_changed())
        self.chips.changed.connect(self.filter_changed)
        sched = db.cache_schedule
        self.sw_sched = Switch(sched["enabled"], on_change=self.sched_changed)
        self.sw_sched.setObjectName("cache_schedule_switch")
        self.sp_every = QSpinBox()
        self.sp_every.setRange(5, 1440)
        self.sp_every.setValue(sched["every_min"])
        self.sp_every.setSuffix(" мин")
        self.sp_every.setFixedWidth(110)
        self.sp_every.setObjectName("cache_every")
        self.sp_every.valueChanged.connect(lambda *_: self.sched_changed())
        self.add(card(row(Field("Источник", self.src_cb), (Field("Статус", self.chips), 1), spacing=14),
                      row(lbl("Автообновление устаревших записей", "h3"), self.sw_sched, lbl("каждые", None), self.sp_every, STRETCH, spacing=10),
                      margins=16, spacing=12))
        self.table_host = col(spacing=8)
        self.add(self.table_host)
        self.fill()
        self.stretch()

    def filter_changed(self):
        self.source_f = self.src_cb.currentData()
        self.status_f = (self.chips.selected or ["all"])[0]
        self.fill()

    def sched_changed(self, *_):
        self.db.cache_schedule.update(enabled=self.sw_sched.isChecked(), every_min=self.sp_every.value())
        self.sp_every.setEnabled(self.sw_sched.isChecked())
        self.ctx.info("Расписание автообновления сохранено." if self.sw_sched.isChecked() else "Автообновление кеша отключено.", timeout=2)

    def rows(self):
        res = []
        for c in self.db.cache:
            if self.source_f != "all" and c["source"] != self.source_f:
                continue
            if self.status_f != "all" and c["status"] != self.status_f:
                continue
            res.append(dict(c, expires=self.db.cache_expires(c)))
        return res

    def fill(self):
        lay = self.table_host.layout()
        clear_layout(lay)
        rows = self.rows()
        if not rows:
            lay.addWidget(empty_state("Записей нет", "Кеш пуст или фильтр ничего не нашёл.", "database"))
            return
        t = DataTable([Col("key", "Ключ кеша", 0), Col("source", "Источник", 150), Col("records", "Записей", 80, "r"),
                       Col("size_kb", "Размер", 90, "r", fmt=human_kb), Col("fetched", "Загружено", 140, fmt=fmt.dt),
                       Col("expires", "Истекает", 140, fmt=fmt.dt), Col("status", "Статус", 150, badge=lambda s: status_text("cache", s))],
                      multi_sort=True, min_stretch=170)
        t.set_rows(rows)
        self.table = t
        self.sel_lbl = lbl("Выбрано: 0", "small")
        t.selection_rows.connect(lambda r: (self.sel_lbl.setText(f"Выбрано: {len(r)}"), self.inv.setEnabled(bool(r))))
        self.inv = btn("Инвалидировать выбранные", "secondary", icon="cancel", on=self.invalidate, enabled=False)
        self.inv.setObjectName("btn_cache_invalidate")
        self.bind("admin_cache.invalidate", self.inv)
        lay.addWidget(t)
        lay.addWidget(row(self.inv, self.sel_lbl, STRETCH, lbl("Shift/Ctrl — выбор нескольких строк; правая кнопка — экспорт в CSV.", "small", wrap=True), spacing=12))
        lay.addWidget(note("Инвалидированная запись не используется: при следующем обращении данные будут загружены заново. "
                           "Если источник недоступен, приложение покажет последние сохранённые данные с пометкой «данные могли устареть».", "info"))

    def invalidate(self):
        ids = {r["id"] for r in self.table.selected_rows()}
        if not ids:
            self.ctx.warn("Выберите записи в таблице.", timeout=3)
            return
        n = self.db.cache_invalidate(ids, self.s.user)
        self.ctx.ok(f"Инвалидировано записей: {n}.")
        self.on_refresh()

    def clear(self):
        db = self.db

        def do():
            n, kb = db.cache_clear(self.s.user)
            self.ctx.ok(f"Кеш очищен: удалено записей — {n}, освобождено {human_kb(kb)}.")
            self.on_refresh()
        if not db.cache:
            self.ctx.info("Кеш уже пуст.", timeout=2)
            return
        ask(self, "Очистить весь кеш?", f"Будет удалено записей: {len(db.cache)} ({human_kb(sum(c['size_kb'] for c in db.cache))}). "
                                         "Следующие запросы к API выполнятся заново, это может занять время и расходует лимиты источников.",
            ok="Очистить кеш", danger=True, on_yes=do)

    def cache_refresh(self):
        if not self.ctx.need_online("Обновление кеша"):
            return
        n = self.db.cache_refresh(self.s.user)
        (self.ctx.ok if n else self.ctx.info)(f"Обновлено записей: {n}." if n else "Все записи актуальны, обновлять нечего.", timeout=4)
        self.on_refresh()

    def on_refresh(self):
        self.rebuild()


# ================================================================ F38 Синхронизация
QUEUE_ENTITY = {"favorite": "Избранное", "event": "Мероприятие", "review": "Отзыв", "subscription": "Подписка", "catalog": "Справочник",
                "user_interest": "Интересы"}
RESOLVE_NOTE = {"server_wins": "приоритет серверной версии", "client_wins": "применена локальная версия"}


@page("admin_sync")
class SyncScreen(Screen):
    def build(self):
        db = self.db
        self.running = False
        run = btn("Запустить синхронизацию", icon="sync", on=self.run_sync, shortcut_hint="Ctrl+Shift+S", enabled=not self.s.offline)
        run.setObjectName("btn_sync_run")
        self.bind("admin_sync.run", run)
        self.b_run = run
        self.header("Синхронизация", "Загрузка данных из внешних API и отправка накопленных офлайн-изменений. Конфликты решаются вручную: "
                                     "серверная версия или локальная.", run)
        q = db.queue
        self.add(row(*[(k, 1) for k in (
            kpi("Последняя синхронизация", fmt.t(mock.LAST_SYNC), fmt.d(mock.LAST_SYNC), icon="sync"),
            kpi("Ожидает отправки", len([x for x in q if x["status"] == "pending"]), "в очереди", icon="clock",
                kind="warning" if any(x["status"] == "pending" for x in q) else None),
            kpi("Конфликты", len([x for x in q if x["status"] == "conflict"]), "нужно решение", icon="warning",
                kind="error" if any(x["status"] == "conflict" for x in q) else None),
            kpi("Ошибки", len([x for x in q if x["status"] == "failed"]), "можно повторить", icon="error",
                kind="error" if any(x["status"] == "failed" for x in q) else None))], spacing=12))
        if self.s.offline:
            self.add(note("Приложение работает офлайн: загрузка из API недоступна, изменения копятся в очереди и будут отправлены после появления связи.", "warning", "Нет подключения"))
        self.prog_box = col(spacing=6)
        self.prog_box.setVisible(False)
        self.bar = QProgressBar()
        self.bar.setObjectName("sync_progress")
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(10)
        self.step_lbl = lbl("", "h3")
        self.log_lbl = lbl("", "mono", wrap=True)
        self.prog_box.layout().addWidget(card(self.step_lbl, self.bar, self.log_lbl, margins=16, spacing=8))
        self.add(self.prog_box)
        lr = getattr(self, "last_run", None)
        if lr:                                           # итог последнего запуска остаётся на экране после обновления очереди
            self.prog_box.setVisible(True)
            self.bar.setRange(0, lr["total"])
            self.bar.setValue(lr["total"])
            self.step_lbl.setText(lr["step"])
            self.log_lbl.setText("\n".join(lr["lines"][-8:]))
        t = DataTable([Col("id", "№", 44, "r"), Col("ts", "Время", 130, fmt=fmt.dt), Col("what", "Сущность · операция", 170),
                       Col("payload", "Изменение", 0), Col("status", "Статус", 132, badge=lambda s: status_text("sync", s)),
                       Col("error", "Примечание", 0, fmt=None), Col("act", "", 140, widget=self.action_cell, export=False)], multi_sort=True, min_stretch=120)
        rows = [dict(x, error=x["error"] or (RESOLVE_NOTE.get(x.get("resolution", ""), "")), act=x["id"],
                     what=f"{QUEUE_ENTITY.get(x['entity'], x['entity'])} · {x['action']}") for x in sorted(q, key=lambda r: r["ts"], reverse=True)]
        t.set_rows(rows)
        self.add(card(lbl("Очередь синхронизации", "h3"), t if rows else empty_state("Очередь пуста", "", "check_circle"), margins=18, spacing=8))
        lt = DataTable([Col("ts", "Время", 140, fmt=fmt.dt), Col("url", "Запрос", 0), Col("status", "Код", 80, "c", widget=lambda r: cell(http_badge(r["status"]), True), export=False),
                        Col("ms", "мс", 70, "r"), Col("cached", "Кеш", 70, "c", fmt=lambda v: "да" if v else "—")], multi_sort=False, min_stretch=200)
        lt.set_rows(db.api_log[:10])
        self.add(card(lbl("Журнал запросов к API (последние 10)", "h3"), lt, margins=18, spacing=8))
        self.stretch()
        if self.params.get("autorun") and not self.s.offline:
            self.params.pop("autorun")
            QTimer.singleShot(0, self.run_sync)

    def action_cell(self, r):
        if r["status"] == "conflict":
            b = btn("Разрешить", "secondary", icon="warning", icon_size=14, on=lambda: self.resolve_dialog(r["id"]))
            b.setObjectName(f"btn_resolve_{r['id']}")
            self.bind("admin_sync.resolve", b)
            return cell(b)
        if r["status"] == "failed":
            b = btn("Повторить", "secondary", icon="refresh", icon_size=14, on=lambda: self.retry(r["id"]))
            b.setObjectName(f"btn_retry_{r['id']}")
            return cell(b)
        return cell(lbl("", None))

    def retry(self, qid):
        self.db.retry_operation(qid, self.s.user)
        self.ctx.info("Операция возвращена в очередь и будет отправлена при следующей синхронизации.", timeout=3)
        self.on_refresh()

    # ---- разрешение конфликта
    def resolve_dialog(self, qid):
        q = next(x for x in self.db.queue if x["id"] == qid)
        d = Dialog(self.ctx.shell, "Разрешить конфликт", f"{QUEUE_ENTITY.get(q['entity'], q['entity'])} · {q['payload']}", width=560, name="conflict_resolve")
        mine = card(lbl("Локальная версия", "h3"), lbl(q["client"] or "—", None, wrap=True), lbl("изменена в офлайн-режиме", "small"), margins=14, spacing=4)
        theirs = card(lbl("Версия на сервере", "h3"), lbl(q["server"] or "—", None, wrap=True), lbl("изменена другим пользователем", "small"), margins=14, spacing=4)
        d.add(note(q["error"] or "Запись изменена на сервере позже, чем на клиенте.", "warning", "Конфликт версий"), row((mine, 1), (theirs, 1), spacing=12),
              lbl("Выберите версию, которая останется в базе. Решение записывается в журнал аудита.", "small", wrap=True))

        def pick(choice):
            self.db.resolve_conflict(qid, choice, self.s.user)
            d.accept()
            self.ctx.ok("Конфликт разрешён: оставлена " + ("серверная версия." if choice == "server" else "локальная версия."))
            self.on_refresh()
        b_srv = btn("Оставить серверную", "secondary", on=lambda: pick("server"))
        b_srv.setObjectName("btn_keep_server")
        b_cli = btn("Применить мою версию", on=lambda: pick("client"))
        b_cli.setObjectName("btn_keep_client")
        d.buttons(btn("Отмена", "ghost", on=d.reject), b_srv, b_cli)
        d.show_modal()
        return d

    # ---- запуск
    def run_sync(self):
        if self.running:
            return True
        if not self.ctx.need_online("Синхронизация"):
            return True
        db = self.db
        only = self.params.get("source_id")
        plan = [s for s in db.sync_plan() if not only or s["id"] == only]
        if not plan:
            self.ctx.warn("Нет включённых источников для синхронизации.", timeout=4)
            return True
        self.running = True
        self.b_run.setEnabled(False)
        self.prog_box.setVisible(True)
        self.bar.setRange(0, len(plan) + 1)
        self.bar.setValue(0)
        self.lines, self.total_records, self.plan, self.i = [], 0, plan, 0
        if self.ctx.test_mode:                 # проверки: без таймеров
            while self.running:
                self.tick()
        else:
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            self.timer.start(450)
        return True

    def tick(self):
        db = self.db
        if self.i < len(self.plan):
            s = self.plan[self.i]
            n = db.sync_source(s["id"])
            self.total_records += n
            self.lines.append(f"{fmt.t(datetime.now())}  GET {host(s['url'])}  200  получено {n}")
            self.step_lbl.setText(f"Источник {self.i + 1} из {len(self.plan)}: {s['name']}")
            self.i += 1
            self.bar.setValue(self.i)
            self.log_lbl.setText("\n".join(self.lines[-8:]))
            return
        applied = db.finish_sync(self.s.user)
        self.lines.append(f"{fmt.t(datetime.now())}  очередь: применено {applied}, конфликтов {len([x for x in db.queue if x['status'] == 'conflict'])}")
        self.bar.setValue(len(self.plan) + 1)
        self.running = False
        if getattr(self, "timer", None):
            self.timer.stop()
        self.ctx.ok(f"Получено записей: {self.total_records}. Отправлено из очереди: {applied}.", title="Синхронизация завершена")
        self.last_run = dict(lines=list(self.lines), total=len(self.plan) + 1, step=f"Готово: источников {len(self.plan)}, записей {self.total_records}")
        self.params.pop("source_id", None)
        self.s.touch()
        self.on_refresh()

    def on_refresh(self):
        if self.running:
            return
        self.rebuild()


# ================================================================ F39 Журнал аудита
@page("admin_audit")
class AuditScreen(Screen):
    def build(self):
        db = self.db
        exp = btn("Экспорт журнала", "secondary", icon="download", on=lambda: self.go("export_wizard", entity="audit"), shortcut_hint="Ctrl+E")
        exp.setObjectName("btn_audit_export")
        self.bind("admin_audit.export", exp)
        self.header("Журнал аудита", "Кто, когда и что изменил. Записи неизменяемы: триггеры БД запрещают UPDATE и DELETE, а роль приложения не имеет на это прав.", exp)
        users = sorted({a["user"] for a in db.audit})
        actions = sorted({a["action"] for a in db.audit})
        entities = sorted({a["entity"] for a in db.audit})
        self.search = search_edit("Поиск по значениям «было / стало»…")
        self.search.setObjectName("audit_search")
        self.cb_user = combo([("", "Все пользователи")] + [(u, u) for u in users])
        self.cb_action = combo([("", "Все действия")] + [(a, a) for a in actions])
        self.cb_entity = combo([("", "Все сущности")] + [(e, e) for e in entities])
        self.d_from, self.d_to = date_filter("Дата с"), date_filter("Дата по")
        for w in (self.cb_user, self.cb_action, self.cb_entity):
            w.currentIndexChanged.connect(lambda *_: self.reset_page())
        for w in (self.d_from, self.d_to):
            w.dateChanged.connect(lambda *_: self.reset_page())
        self.search.textChanged.connect(lambda *_: self.reset_page())
        self.add(card(row((self.search, 2), Field("", self.cb_user), Field("", self.cb_action), Field("", self.cb_entity), spacing=10),
                      row(Field("С даты", self.d_from), Field("По дату", self.d_to), STRETCH, spacing=10), margins=16, spacing=10))
        self.table_host = col(spacing=8)
        self.add(self.table_host)
        self.pager = PageBar(0, db.settings["page_size"])
        self.pager.page_changed.connect(lambda _: self.fill())
        self.add(self.pager)
        self.fill()
        self.stretch()

    def reset_page(self):
        self.pager.page = 1
        self.fill()

    def rows(self):
        q = self.search.text().strip().lower()
        f1, f2 = date_value(self.d_from), date_value(self.d_to)
        res = []
        for a in self.db.audit:
            if self.cb_user.currentData() and a["user"] != self.cb_user.currentData():
                continue
            if self.cb_action.currentData() and a["action"] != self.cb_action.currentData():
                continue
            if self.cb_entity.currentData() and a["entity"] != self.cb_entity.currentData():
                continue
            if f1 and a["ts"].date() < f1:
                continue
            if f2 and a["ts"].date() > f2:
                continue
            if q and q not in (a["before"] + " " + a["after"] + " " + a["entity"]).lower():
                continue
            res.append(a)
        return res

    def fill(self):
        lay = self.table_host.layout()
        clear_layout(lay)
        rows = self.rows()
        self.pager.set_total(len(rows))
        if not rows:
            lay.addWidget(empty_state("Записей не найдено", "Измените фильтры или период.", "search"))
            return
        t = DataTable([Col("id", "№", 50, "r"), Col("ts", "Время", 140, fmt=fmt.dt), Col("user", "Пользователь", 110),
                       Col("action", "Действие", 110, badge=lambda a: (a, ACTION_BADGE.get(a, "neutral"))), Col("entity", "Сущность", 120),
                       Col("entity_id", "ID", 60, "r"), Col("before", "Было", 0), Col("after", "Стало", 0)], multi_sort=True, min_stretch=150)
        t.set_rows(paginate(rows, self.pager.page, self.pager.size))
        self.table = t
        lay.addWidget(t)
        lay.addWidget(lbl("Записи нельзя изменить или удалить; архивация по сроку хранения выполняется отдельной задачей БД. Правая кнопка мыши — CSV выбранных строк.", "small", wrap=True))

    def on_refresh(self):
        self.rebuild()


# ================================================================ F40 Журналы приложения
LEVELS = [("all", "Все"), ("DEBUG", "DEBUG"), ("INFO", "INFO"), ("WARNING", "WARNING"), ("ERROR", "ERROR")]


@page("admin_logs")
class LogsScreen(Screen):
    def build(self):
        db = self.db
        save = btn("Сохранить в файл", "secondary", icon="download", on=self.save_file)
        save.setObjectName("btn_logs_save")
        self.header("Журналы приложения", "Технический журнал: запросы к API, синхронизация, ошибки. Новые записи сверху. Уровень DEBUG включается в настройках развёртывания.", save)
        counts = {k: len([x for x in db.logs if k == "all" or x[1] == k]) for k, _ in LEVELS}
        self.level = getattr(self, "level", "all")
        self.chips = ChipGroup([(k, f"{t} ({counts[k]})") for k, t in LEVELS], multi=False, selected=[self.level])
        self.chips.changed.connect(self.filter_changed)
        self.bind("admin_logs.filter", self.chips)
        self.search = search_edit("Поиск по тексту сообщения…")
        self.search.setObjectName("logs_search")
        self.search.setFixedWidth(320)
        self.search.setText(getattr(self, "_q", ""))
        self.search.textChanged.connect(lambda *_: self.reset_page())
        self.add(row((self.chips, 1), self.search, spacing=12))
        self.table_host = col(spacing=8)
        self.add(self.table_host)
        self.pager = PageBar(0, 20)
        self.pager.page_changed.connect(lambda _: self.fill())
        self.add(self.pager)
        self.fill()
        self.stretch()

    def filter_changed(self):
        self.level = (self.chips.selected or ["all"])[0]
        self.reset_page()

    def reset_page(self):
        self.pager.page = 1
        self.fill()

    def rows(self):
        q = self.search.text().strip().lower()
        res = []
        for ts, lv, msg in reversed(self.db.logs):
            if self.level != "all" and lv != self.level:
                continue
            if q and q not in msg.lower():
                continue
            res.append(dict(ts=ts, level=lv, msg=msg))
        return res

    def fill(self):
        lay = self.table_host.layout()
        clear_layout(lay)
        rows = self.rows()
        self.pager.set_total(len(rows))
        self.filtered = rows
        if not rows:
            lay.addWidget(empty_state("Записей нет", "Измените уровень или строку поиска.", "search"))
            return
        t = DataTable([Col("ts", "Время", 160, fmt=lambda v: v.strftime("%d.%m.%Y %H:%M:%S")),
                       Col("level", "Уровень", 120, badge=lambda l: status_text("level", l)), Col("msg", "Сообщение", 0)], multi_sort=True, min_stretch=300)
        t.set_rows(paginate(rows, self.pager.page, self.pager.size))
        self.table = t
        lay.addWidget(t)

    def save_file(self):
        path = os.path.join(out_dir(self.ctx), f"afisha11_logs_{datetime.now():%Y%m%d_%H%M%S}.csv")
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["Время", "Уровень", "Сообщение"])
            for r in getattr(self, "filtered", self.rows()):
                w.writerow([r["ts"].strftime("%Y-%m-%d %H:%M:%S"), r["level"], r["msg"]])
        self.ctx.ok(f"Сохранено строк: {len(self.filtered)}. Файл: {path}", title="Журнал сохранён")

    def on_refresh(self):
        self._q = self.search.text()
        self.rebuild()
