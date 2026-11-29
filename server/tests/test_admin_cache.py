"""Администрирование: кеш внешних API (методы 117–121; АДМ-05, ВНЕ-06, ПТ-27, ПТ-28; экран F37).

Проверяется: список записей со статусами «свежая / устаревшая / инвалидирована / ошибка» (статус вычисляется по сроку), фильтры,
сортировка, сводка и число записей к удалению; инвалидация (запись остаётся, но не используется и загружается заново), очистка
(источник или весь кеш), обновление (запрос к источнику по тем же правилам, что у боевых запросов, лимиты вызова, остаток списком
номеров, неудача не портит старую копию, запись восстанавливается по адресу и ключу и не плодит «двойников»); автообновление по
расписанию для источников без загрузчика; запись действий администратора в журнал аудита.

Записи кеша создаются настоящим клиентом внешних API (fetch_json) на подменённом сервере: так проверяется то, что обновление
соберёт запрос ровно таким, каким он был, а не таким, каким его представляет себе тест."""
import itertools
from datetime import timedelta

import pytest

from app.db.session import run_tx
from app.integrations import http
from app.integrations.http import ExternalApiError, TransportError
from app.services import api_cache
from tests.conftest import call, scalar
from tests.ext_support import KEY, row, sql
from tests.helpers import add_entry, ago
from tests.netfake import fail, ok

LONG_AGO = "now() - interval '2 hours'"


def put(source, path, **params):
    """Боевой запрос через клиент внешних API: свежий ответ записывается в кеш."""
    return http.fetch_json(source["code"], path, params or None)


def entry_of(source, path):
    """Номер записи кеша по пути запроса: адрес записи начинается с адреса источника и этого пути (параметры идут после «?»)."""
    found = row("SELECT id FROM api_cache WHERE api_source_id = %s AND starts_with(request_url, %s) ORDER BY id",
                source["id"], source["base_url"] + path)
    assert found is not None, path
    return found[0]


def entry_row(entry_id):
    return row("SELECT status, response_body, fetched_at, expires_at, hit_count, error_message FROM api_cache WHERE id = %s", entry_id)


def age(entry_id, *, expired=True):
    """Состарить запись: получена два часа назад, срок вышел час назад (или ещё не вышел)."""
    sql("UPDATE api_cache SET fetched_at = now() - interval '2 hours', expires_at = now() %s interval '1 hour' WHERE id = %%s"
        % ("-" if expired else "+"), entry_id)


def audit_mark():
    return scalar("SELECT COALESCE(max(id), 0) FROM audit_log")


def audit_after(mark, action):
    return sql("SELECT user_id, severity, new_values FROM audit_log WHERE entity_type = 'api_cache' AND action = %s AND id > %s ORDER BY id",
               action, mark).fetchall()


@pytest.fixture()
def src(make_source, net):
    """Источник для опытов с кешем: час жизни записей, без повторов, частота запросов не мешает."""
    return make_source(retry_count=0, rate_limit_per_sec=100)


# ---------------------------------------------------------------- список (117)

def test_list_shows_computed_statuses_and_hides_bodies(client, admin, make_source):
    a, b = make_source(), make_source()
    base = a["base_url"]
    fresh = add_entry(a["id"], url=base + "/fresh", hits=3, last_hit=ago(minutes=5))
    stale = add_entry(a["id"], url=base + "/stale", expires=ago(hours=1), fetched=ago(hours=3))
    invalidated = add_entry(a["id"], url=base + "/invalidated", status="invalidated")
    failed = add_entry(a["id"], url=base + "/failed", status="error", error="HTTP 500")
    other = add_entry(b["id"], url=b["base_url"] + "/fresh")

    def listed(**params):
        r = call(client, "GET", "/admin/cache", admin, params={"page_size": 50, **params})
        assert r.status_code == 200, r.text
        return r.json()

    page = listed(source_id=a["id"])
    by_id = {i["id"]: i for i in page["items"]}
    assert set(by_id) == {fresh, stale, invalidated, failed} and page["total"] == 4
    assert {i: by_id[i]["status"] for i in by_id} == {fresh: "fresh", stale: "stale", invalidated: "invalidated", failed: "error"}
    item = by_id[fresh]
    assert set(item) == {"id", "source", "request_url", "status", "http_status", "size_bytes", "hit_count", "fetched_at", "expires_at",
                         "expires_in_sec", "last_hit_at", "error_message"}                                    # тела ответа и ключа записи среди них нет
    assert item["source"] == {"id": a["id"], "code": a["code"], "name": a["name"]}
    assert item["request_url"] == base + "/fresh" and item["hit_count"] == 3 and item["size_bytes"] > 0 and item["http_status"] == 200
    assert 3500 < item["expires_in_sec"] <= 3600 and item["last_hit_at"] is not None
    assert -3700 < by_id[stale]["expires_in_sec"] < -3500                                                    # срок вышел — число отрицательное
    assert by_id[failed]["error_message"] == "HTTP 500" and by_id[failed]["http_status"] == 500 and by_id[failed]["size_bytes"] == 0
    assert [i["id"] for i in listed(source_id=b["id"])["items"]] == [other]
    assert listed(source_id=99999999)["items"] == []                                                          # неизвестный источник в фильтре — пусто


def test_list_filters_sort_and_pages(client, admin, make_source):
    a = make_source()
    base = a["base_url"]
    ids = {
        "alpha": add_entry(a["id"], url=base + "/alpha", fetched=ago(hours=5), expires=ago(hours=-5), body={"v": "x" * 10}, hits=1),
        "beta": add_entry(a["id"], url=base + "/beta_100%", fetched=ago(hours=4), expires=ago(hours=1), body={"v": "x" * 1000}, hits=9),
        "gamma": add_entry(a["id"], url=base + "/gamma", fetched=ago(hours=3), expires=ago(hours=-2), body={"v": "x" * 100}, hits=5, status="invalidated"),
        "delta": add_entry(a["id"], url=base + "/delta", fetched=ago(hours=2), expires=ago(hours=-3), status="error"),
    }

    def names(**params):
        r = call(client, "GET", "/admin/cache", admin, params={"source_id": a["id"], "page_size": 50, **params})
        assert r.status_code == 200, r.text
        back = {v: k for k, v in ids.items()}
        return [back[i["id"]] for i in r.json()["items"]]

    assert names() == ["delta", "gamma", "beta", "alpha"]                                                    # новые по времени получения — первыми
    assert names(sort="fetched_at") == ["alpha", "beta", "gamma", "delta"]
    assert names(sort="-expires_at") == ["alpha", "delta", "gamma", "beta"]                                    # сроки: +5 ч, +3 ч, +2 ч, у beta уже вышел
    assert names(sort="-size_bytes") == ["beta", "gamma", "alpha", "delta"]                                   # у записи-ошибки ответа нет, размер 0
    assert names(sort="-hit_count") == ["beta", "gamma", "alpha", "delta"]
    assert names(sort="status") == ["delta", "alpha", "gamma", "beta"]                                        # по алфавиту: error, fresh, invalidated, stale
    assert names(status="fresh") == ["alpha"] and names(status="stale") == ["beta"]
    assert names(status="invalidated,error") == ["delta", "gamma"]
    assert names(q="BETA") == ["beta"]                                                                        # без учёта регистра
    assert names(q="100%") == ["beta"] and names(q="%") == ["beta"]                                           # «%» ищется как символ, а не как шаблон
    assert names(q="_") == ["beta"] and names(q="a_p") == []                                                  # и «_» тоже
    first = call(client, "GET", "/admin/cache", admin, params={"source_id": a["id"], "page_size": 3}).json()
    assert first["total"] == 4 and first["pages"] == 2 and len(first["items"]) == 3
    assert names(page_size=3, page=2) == ["alpha"]
    for bad in ({"status": "bogus"}, {"source_id": 0}, {"source_id": "abc"}, {"sort": "request_params"}, {"page": 0}, {"q": "x" * 101}):
        assert call(client, "GET", "/admin/cache", admin, params=bad).status_code == 422, bad


# ---------------------------------------------------------------- сводка (118)

def test_stats_totals_sources_and_purgeable(client, admin, make_source):
    a, b, empty = make_source(auto_sync_enabled=True, sync_interval_min=45), make_source(), make_source()
    add_entry(a["id"], body={"v": 1}, hits=2)
    add_entry(a["id"], body={"v": 2}, expires=ago(hours=1), hits=3)
    add_entry(a["id"], body={"v": 3}, status="invalidated")
    add_entry(a["id"], status="error")
    add_entry(b["id"], body={"v": 4}, hits=7)
    keep = run_tx(api_cache.keep_days, readonly=True)
    before = call(client, "GET", "/admin/cache/stats", admin).json()
    add_entry(a["id"], body={"v": 5}, expires=ago(days=keep + 5), fetched=ago(days=keep + 6))                   # просрочена дольше срока хранения
    add_entry(a["id"], body={"v": 6}, expires=ago(days=keep - 1), fetched=ago(days=keep))                       # просрочена, но ещё хранится
    r = call(client, "GET", "/admin/cache/stats", admin)
    assert r.status_code == 200, r.text
    stats = r.json()
    assert stats["keep_days"] == keep and stats["purgeable"] == before["purgeable"] + 1
    rows = {s["code"]: s for s in stats["by_source"]}
    mine = rows[a["code"]]
    assert (mine["entries"], mine["fresh"], mine["stale"], mine["invalidated"], mine["error"]) == (6, 1, 3, 1, 1)
    assert mine["hits"] == 5 and mine["last_fetched_at"] is not None
    assert mine["size_bytes"] == scalar("SELECT sum(size_bytes) FROM api_cache WHERE api_source_id = %s", a["id"])
    assert (mine["is_enabled"], mine["auto_sync_enabled"], mine["sync_interval_min"]) == (True, True, 45) and mine["next_sync_at"] is not None
    assert rows[b["code"]]["entries"] == 1 and rows[b["code"]]["hits"] == 7 and rows[b["code"]]["next_sync_at"] is None
    zero = rows[empty["code"]]                                                                               # источник без записей тоже в списке
    assert (zero["entries"], zero["size_bytes"], zero["fresh"], zero["stale"], zero["hits"], zero["last_fetched_at"]) == (0, 0, 0, 0, 0, None)
    totals = stats["totals"]
    assert totals["entries"] == sum(s["entries"] for s in stats["by_source"]) == scalar("SELECT count(*) FROM api_cache")
    assert totals["size_bytes"] == sum(s["size_bytes"] for s in stats["by_source"]) and totals["hits"] == sum(s["hits"] for s in stats["by_source"])
    assert totals["fresh"] + totals["stale"] + totals["invalidated"] + totals["error"] == totals["entries"]


# ---------------------------------------------------------------- инвалидация (119)

def test_invalidated_entry_is_not_used_and_is_loaded_again(client, admin, src, net):
    """ПТ-28: инвалидированная запись не используется и загружается заново."""
    counter = itertools.count(1)
    net.when("/events", lambda url, params: ok({"n": next(counter)}))
    assert put(src, "/events", page=1).data == {"n": 1} and put(src, "/events", page=1).from_cache is True        # второй раз — из кеша
    entry = entry_of(src, "/events")
    assert len(net.calls) == 1
    mark = audit_mark()
    r = call(client, "POST", "/admin/cache/invalidate", admin, json={"ids": [entry]})
    assert r.status_code == 200 and r.json() == {"matched": 1, "changed": 1, "freed_bytes": 0}
    assert entry_row(entry)[0] == "invalidated" and entry_row(entry)[1] == {"n": 1}                               # запись на месте, но не в работе
    again = put(src, "/events", page=1)
    assert again.from_cache is False and again.data == {"n": 2} and len(net.calls) == 2                          # ушёл настоящий запрос
    assert entry_row(entry)[0] == "ok" and entry_row(entry)[1] == {"n": 2}                                        # и запись снова в строю
    assert scalar("SELECT count(*) FROM api_cache WHERE api_source_id = %s", src["id"]) == 1                      # без «двойника»
    (user_id, severity, new), = audit_after(mark, "update")
    assert (user_id, severity) == (admin["id"], "info") and new == {"status": "invalidated", "changed": 1, "ids": [entry]}


def test_invalidated_entry_is_not_a_fallback_but_a_stale_one_is(client, admin, src, net):
    """Устаревшая запись при недоступном источнике отдаётся с пометкой (ПТ-27), а инвалидированная — нет: администратор запретил ей верить."""
    net.when("/a", ok({"who": "a"}))
    net.when("/b", ok({"who": "b"}))
    put(src, "/a")
    put(src, "/b")
    for part in ("/a", "/b"):
        age(entry_of(src, part))
    call(client, "POST", "/admin/cache/invalidate", admin, json={"ids": [entry_of(src, "/b")]})
    net.default = TransportError("нет соединения")
    net.rules.clear()
    stale = put(src, "/a")
    assert stale.stale is True and stale.from_cache is True and stale.data == {"who": "a"}
    with pytest.raises(ExternalApiError):
        put(src, "/b")


def test_invalidate_counts_what_exists_and_what_changed(client, admin, src, net):
    for path in ("/one", "/two", "/three"):
        put(src, path)
    one, two, three = (entry_of(src, p) for p in ("/one", "/two", "/three"))
    sql("UPDATE api_cache SET status = 'invalidated' WHERE id = %s", two)                                      # уже инвалидирована
    sql("UPDATE api_cache SET status = 'error', response_body = NULL, error_message = 'HTTP 500' WHERE id = %s", three)
    mark = audit_mark()
    r = call(client, "POST", "/admin/cache/invalidate", admin, json={"ids": [one, two, three, 99999999, one]})   # повтор номера и чужой номер
    assert r.status_code == 200 and r.json() == {"matched": 3, "changed": 1, "freed_bytes": 0}
    assert [entry_row(i)[0] for i in (one, two, three)] == ["invalidated", "invalidated", "error"]
    again = call(client, "POST", "/admin/cache/invalidate", admin, json={"ids": [one, two, three]})
    assert again.json() == {"matched": 3, "changed": 0, "freed_bytes": 0}                                       # повтор безвреден
    assert len(audit_after(mark, "update")) == 1                                                              # а в аудите — только реальное изменение
    nothing = call(client, "POST", "/admin/cache/invalidate", admin, json={"ids": [99999998]})
    assert nothing.status_code == 200 and nothing.json() == {"matched": 0, "changed": 0, "freed_bytes": 0}


def test_invalidate_a_whole_source_leaves_others_alone(client, admin, make_source, net):
    a, b = make_source(), make_source()
    for path in ("/x", "/y"):
        put(a, path)
    put(b, "/x")
    mark = audit_mark()
    r = call(client, "POST", "/admin/cache/invalidate", admin, json={"source_id": a["id"]})
    assert r.status_code == 200 and r.json() == {"matched": 2, "changed": 2, "freed_bytes": 0}
    assert scalar("SELECT count(*) FROM api_cache WHERE api_source_id = %s AND status = 'invalidated'", a["id"]) == 2
    assert scalar("SELECT status FROM api_cache WHERE api_source_id = %s", b["id"]) == "ok"
    (user_id, severity, new), = audit_after(mark, "update")
    assert new == {"status": "invalidated", "changed": 2, "source_id": a["id"]}
    assert call(client, "POST", "/admin/cache/invalidate", admin, json={"source_id": 99999999}).status_code == 404


@pytest.mark.parametrize("path", ["/admin/cache/invalidate", "/admin/cache/refresh"])
def test_selection_must_name_ids_or_a_source(client, admin, path):
    for body in ({}, {"ids": []}, {"ids": [1], "source_id": 1}, {"ids": [0]}, {"ids": [-3]}, {"ids": ["a"]}, {"ids": list(range(1, 1002))},
                 {"source_id": 0}, {"source_id": "x"}, {"ids": [1], "surprise": True}, {"ids": 5}):
        assert call(client, "POST", path, admin, json=body).status_code == 422, body
    far = list(range(10 ** 9, 10 ** 9 + 1000))                                                                  # заведомо несуществующие номера
    assert call(client, "POST", path, admin, json={"ids": far}).status_code == 200                                    # ровно 1000 — можно


# ---------------------------------------------------------------- очистка (120)

def test_clear_one_source(client, admin, make_source, net):
    a, b = make_source(), make_source()
    for path in ("/x", "/y", "/z"):
        put(a, path)
    put(b, "/x")
    add_entry(a["id"], status="error")
    freed = scalar("SELECT sum(size_bytes) FROM api_cache WHERE api_source_id = %s", a["id"])
    logs_before = scalar("SELECT count(*) FROM api_request_log WHERE api_source_id = %s", a["id"])
    mark = audit_mark()
    r = call(client, "POST", "/admin/cache/clear", admin, json={"source_id": a["id"]})
    assert r.status_code == 200 and r.json() == {"matched": 4, "changed": 4, "freed_bytes": freed} and freed > 0
    assert scalar("SELECT count(*) FROM api_cache WHERE api_source_id = %s", a["id"]) == 0
    assert scalar("SELECT count(*) FROM api_cache WHERE api_source_id = %s", b["id"]) == 1
    assert scalar("SELECT count(*) FROM api_request_log WHERE api_source_id = %s", a["id"]) == logs_before       # журнал запросов и источник целы
    assert scalar("SELECT count(*) FROM api_source WHERE id = %s", a["id"]) == 1
    (user_id, severity, new), = audit_after(mark, "purge")
    assert (user_id, severity) == (admin["id"], "info") and new == {"deleted": 4, "freed_bytes": freed, "scope": "source", "source_id": a["id"]}
    calls = len(net.calls)
    assert put(a, "/x").from_cache is False and len(net.calls) == calls + 1                                         # после очистки — снова запрос к источнику
    second = call(client, "POST", "/admin/cache/clear", admin, json={"source_id": a["id"]})                          # запись, созданная заново
    nothing = call(client, "POST", "/admin/cache/clear", admin, json={"source_id": make_source()["id"]})            # источник без записей
    assert second.status_code == 200 and second.json()["matched"] == 1
    assert nothing.status_code == 200 and nothing.json() == {"matched": 0, "changed": 0, "freed_bytes": 0}
    assert len(audit_after(mark, "purge")) == 2                                                                 # пустая очистка записи в аудите не оставляет


def test_clear_everything(client, admin, make_source, net):
    a, b = make_source(), make_source()
    put(a, "/x")
    put(b, "/x")
    total = scalar("SELECT count(*) FROM api_cache")
    mark = audit_mark()
    r = call(client, "POST", "/admin/cache/clear", admin, json={"all": True})
    assert r.status_code == 200 and r.json()["matched"] == r.json()["changed"] == total and total >= 2
    assert scalar("SELECT count(*) FROM api_cache") == 0 and scalar("SELECT count(*) FROM api_source WHERE id = ANY(%s)", [a["id"], b["id"]]) == 2
    (user_id, severity, new), = audit_after(mark, "purge")
    assert (user_id, severity) == (admin["id"], "warning") and new["scope"] == "all" and new["deleted"] == total and "source_id" not in new


def test_clear_needs_an_explicit_target(client, admin, make_source):
    src = make_source()
    entry = add_entry(src["id"])
    for body in ({}, {"all": False}, {"source_id": src["id"], "all": True}, {"all": "yes please"}, {"source_id": 0}, {"all": True, "surprise": 1}):
        assert call(client, "POST", "/admin/cache/clear", admin, json=body).status_code == 422, body
    assert call(client, "POST", "/admin/cache/clear", admin, json={"source_id": 99999999}).status_code == 404
    assert scalar("SELECT count(*) FROM api_cache WHERE id = %s", entry) == 1                                        # отказ ничего не удалил


# ---------------------------------------------------------------- восстановление запроса по записи

def test_request_is_rebuilt_from_the_entry_and_checked_against_its_key():
    base = "https://api.x.example.com/v1"
    params = {"lang": "ru", "page": 2, "q": "кафе", "flag": True, "ratio": 0.5}
    entry = {"request_url": base + "/events/?flag=True&lang=ru&page=2&q=%D0%BA%D0%B0%D1%84%D0%B5&ratio=0.5", "request_params": params,
             "cache_key": http.cache_key(base + "/events/", params)}
    assert api_cache.derive_request(entry, base) == ("/events/", params)
    assert api_cache.derive_request(entry, base + "/") == ("/events/", params)                                    # хвостовой «/» в адресе источника не мешает
    bare = {"request_url": base + "/", "request_params": {}, "cache_key": http.cache_key(base + "/", {})}
    assert api_cache.derive_request(bare, base) == ("/", {})
    nothing = {"request_url": base + "/ping", "request_params": None, "cache_key": http.cache_key(base + "/ping", {})}
    assert api_cache.derive_request(nothing, base) == ("/ping", {})
    with pytest.raises(ValueError, match="адрес источника изменился"):
        api_cache.derive_request(entry, "https://other.example.org/v1")
    with pytest.raises(ValueError, match="адрес источника изменился"):                                            # v10 — не продолжение v1
        api_cache.derive_request(dict(entry, request_url="https://api.x.example.com/v10/events/"), base)
    with pytest.raises(ValueError, match="не удалось восстановить"):
        api_cache.derive_request(dict(entry, request_params={"lang": "ru"}), base)
    with pytest.raises(ValueError, match="не удалось восстановить"):
        api_cache.derive_request(dict(entry, cache_key="0" * 64), base)
    with pytest.raises(ValueError, match="не сохранены"):
        api_cache.derive_request(dict(entry, request_params=["lang"]), base)


# ---------------------------------------------------------------- обновление (121)

def test_refresh_by_ids_updates_exactly_those_entries(client, admin, src, net):
    counter = itertools.count(1)
    net.when("/events", lambda url, params: ok({"n": next(counter), "page": params.get("page")}))
    net.when("/places", ok({"place": True}))
    put(src, "/events", page=1)
    put(src, "/events", page=2)
    put(src, "/places", q="кафе", limit=5)
    assert put(src, "/places", q="кафе", limit=5).from_cache is True                                           # один «хит»: счётчик не должен потеряться
    page1, page2, places = (entry_of(src, p) for p in ("/events?page=1", "/events?page=2", "/places"))
    age(page1)
    sql("UPDATE api_cache SET status = 'invalidated' WHERE id = %s", page2)
    hits = entry_row(places)[4]
    net.calls.clear()
    net.when("/places", ok({"place": "new"}))
    started = ago(seconds=1)
    mark = audit_mark()
    r = call(client, "POST", "/admin/cache/refresh", admin, json={"ids": [places, page2, page1]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert {k: body[k] for k in ("selected", "processed", "refreshed", "failed", "remaining", "remaining_ids", "errors")} == {
        "selected": 3, "processed": 3, "refreshed": 3, "failed": 0, "remaining": 0, "remaining_ids": [], "errors": []}
    assert isinstance(body["duration_ms"], int)
    sent = [(c["url"].replace(src["base_url"], ""), c["params"]) for c in net.calls]
    assert sorted(map(repr, sent)) == sorted(map(repr, [("/events", {"page": 1}), ("/events", {"page": 2}), ("/places", {"q": "кафе", "limit": 5})]))
    assert scalar("SELECT count(*) FROM api_cache WHERE api_source_id = %s", src["id"]) == 3                       # новых записей нет — обновлены прежние
    for entry_id in (page1, page2, places):
        status, data, fetched, expires, _, error = entry_row(entry_id)
        assert status == "ok" and error is None and fetched >= started and expires > fetched + timedelta(seconds=3590)
    assert entry_row(places)[1] == {"place": "new"} and entry_row(page1)[1]["page"] == 1 and entry_row(page2)[1]["page"] == 2
    assert entry_row(places)[4] == hits                                                                         # обновление чужих «хитов» не стирает
    log = sql("SELECT user_id, from_cache, attempt FROM api_request_log WHERE api_source_id = %s ORDER BY id DESC LIMIT 3", src["id"]).fetchall()
    assert [tuple(r) for r in log] == [(admin["id"], False, 1)] * 3                                             # кто обновлял — виден в журнале запросов
    (user_id, severity, new), = audit_after(mark, "sync")
    assert (user_id, severity) == (admin["id"], "info") and new == {"selected": 3, "refreshed": 3, "failed": 0, "ids": sorted([page1, page2, places])}


def test_refresh_of_a_source_takes_only_entries_that_need_it(client, admin, src, net):
    net.when("/", ok({"v": "old"}))
    for path in ("/fresh", "/stale1", "/stale2", "/invalid", "/broken"):
        put(src, path)
    fresh, stale1, stale2, invalid, broken = (entry_of(src, p) for p in ("/fresh", "/stale1", "/stale2", "/invalid", "/broken"))
    age(stale1)
    age(stale2)
    sql("UPDATE api_cache SET status = 'invalidated' WHERE id = %s", invalid)
    sql("UPDATE api_cache SET status = 'error', response_body = NULL, error_message = 'HTTP 500' WHERE id = %s", broken)
    fresh_before = entry_row(fresh)
    net.calls.clear()
    net.when("/", ok({"v": "new"}))
    r = call(client, "POST", "/admin/cache/refresh", admin, json={"source_id": src["id"]})
    assert r.status_code == 200, r.text
    assert (r.json()["selected"], r.json()["processed"], r.json()["refreshed"], r.json()["failed"]) == (4, 4, 4, 0)
    assert sorted(c["url"].replace(src["base_url"], "") for c in net.calls) == ["/broken", "/invalid", "/stale1", "/stale2"]   # свежую не трогали
    assert entry_row(fresh) == fresh_before
    assert all(entry_row(i)[0] == "ok" and entry_row(i)[1] == {"v": "new"} and entry_row(i)[5] is None for i in (stale1, stale2, invalid, broken))
    again = call(client, "POST", "/admin/cache/refresh", admin, json={"source_id": src["id"]})
    assert (again.json()["selected"], again.json()["processed"]) == (0, 0) and len(net.calls) == 4                   # обновлять больше нечего


def test_failed_refresh_keeps_the_old_copy(client, admin, src, net):
    for path in ("/good", "/bad", "/down"):
        put(src, path)
    good, bad, down = (entry_of(src, p) for p in ("/good", "/bad", "/down"))
    for entry_id in (good, bad, down):
        age(entry_id)
    before = {i: entry_row(i) for i in (bad, down)}
    net.rules.clear()
    net.when("/good", ok({"v": "fresh"}))
    net.when("/bad", fail(500))
    net.when("/down", TransportError("таймаут 10 с"))
    mark = audit_mark()
    r = call(client, "POST", "/admin/cache/refresh", admin, json={"ids": [good, bad, down]})
    body = r.json()
    assert (body["refreshed"], body["failed"], body["processed"], body["remaining"]) == (1, 2, 3, 0)
    errors = {e["id"]: e for e in body["errors"]}
    assert set(errors) == {bad, down} and "HTTP 500" in errors[bad]["error"] and "таймаут 10 с" in errors[down]["error"]
    assert errors[bad]["request_url"].endswith("/bad") and src["name"] in errors[bad]["error"]
    assert {i: entry_row(i) for i in (bad, down)} == before                                                      # неудача старую копию не тронула
    assert entry_row(good)[1] == {"v": "fresh"} and entry_row(good)[0] == "ok"
    net.default = TransportError("источник лежит")
    net.rules.clear()
    kept = put(src, "/bad")
    assert kept.stale is True and kept.data == before[bad][1]                                                    # и страховочная копия на месте
    (user_id, severity, new), = audit_after(mark, "sync")
    assert severity == "warning" and (new["refreshed"], new["failed"]) == (1, 2)
    assert scalar("SELECT last_status FROM api_source WHERE id = %s", src["id"]) == "error"


def test_refresh_reports_only_the_first_failures(client, admin, src, net):
    for i in range(12):
        put(src, "/item/%02d" % i)
    ids = [entry_of(src, "/item/%02d" % i) for i in range(12)]
    net.default = fail(503)
    body = call(client, "POST", "/admin/cache/refresh", admin, json={"ids": ids}).json()
    assert body["failed"] == 12 and body["refreshed"] == 0 and len(body["errors"]) == api_cache.ERRORS_LIMIT == 10


def test_refresh_is_done_in_portions_and_the_rest_is_returned_as_ids(client, admin, src, net, monkeypatch):
    monkeypatch.setattr(api_cache, "REFRESH_LIMIT", 3)
    for i in range(7):
        put(src, "/item/%d" % i)
    ids = [entry_of(src, "/item/%d" % i) for i in range(7)]
    for position, entry_id in enumerate(ids):
        sql("UPDATE api_cache SET fetched_at = now() - interval '20 hours', expires_at = now() - interval '%s hours' WHERE id = %%s"
            % (10 - position), entry_id)                                                                           # самая давняя — /item/0
    net.calls.clear()
    first = call(client, "POST", "/admin/cache/refresh", admin, json={"source_id": src["id"]}).json()
    assert (first["selected"], first["processed"], first["remaining"]) == (7, 3, 4)
    assert first["remaining_ids"] == ids[3:]                                                                       # первыми обновляются давнишние
    assert [c["url"].replace(src["base_url"], "") for c in net.calls] == ["/item/0", "/item/1", "/item/2"]
    second = call(client, "POST", "/admin/cache/refresh", admin, json={"ids": first["remaining_ids"]}).json()
    assert (second["selected"], second["processed"], second["remaining"], second["remaining_ids"]) == (4, 3, 1, ids[6:])
    third = call(client, "POST", "/admin/cache/refresh", admin, json={"ids": second["remaining_ids"]}).json()
    assert (third["selected"], third["processed"], third["remaining"], third["remaining_ids"]) == (1, 1, 0, [])
    assert all(entry_row(i)[3] > ago(minutes=-59) for i in ids)                                                  # к концу все обновлены
    assert len(net.calls) == 7                                                                                    # и каждая — ровно один раз


def test_refresh_stops_when_the_time_budget_is_spent(client, admin, src, net, monkeypatch):
    monkeypatch.setattr(api_cache, "REFRESH_BUDGET_SEC", 0)
    for i in range(4):
        put(src, "/item/%d" % i)
    ids = [entry_of(src, "/item/%d" % i) for i in range(4)]
    net.calls.clear()
    body = call(client, "POST", "/admin/cache/refresh", admin, json={"ids": ids}).json()
    assert (body["processed"], body["remaining"], body["remaining_ids"]) == (1, 3, ids[1:]) and len(net.calls) == 1   # хотя бы одна запись — всегда


def test_refresh_remaining_ids_are_capped(client, admin, src, net, monkeypatch):
    monkeypatch.setattr(api_cache, "REFRESH_LIMIT", 1)
    monkeypatch.setattr(api_cache, "REMAINING_IDS_LIMIT", 2)
    for i in range(5):
        put(src, "/item/%d" % i)
    ids = [entry_of(src, "/item/%d" % i) for i in range(5)]
    body = call(client, "POST", "/admin/cache/refresh", admin, json={"ids": ids}).json()
    assert (body["processed"], body["remaining"], body["remaining_ids"]) == (1, 4, ids[1:3])                    # счёт полный, список номеров — по лимиту


def test_refresh_of_a_disabled_source_does_not_reach_the_network(client, admin, src, net):
    put(src, "/x")
    entry = entry_of(src, "/x")
    age(entry)
    before = entry_row(entry)
    assert call(client, "PATCH", "/admin/api-sources/%d" % src["id"], admin, json={"is_enabled": False}).status_code == 200
    net.calls.clear()
    body = call(client, "POST", "/admin/cache/refresh", admin, json={"ids": [entry]}).json()
    assert (body["refreshed"], body["failed"]) == (0, 1) and "отключён" in body["errors"][0]["error"]
    assert net.calls == [] and entry_row(entry) == before


def test_refresh_when_caching_is_switched_off(client, admin, src, net):
    put(src, "/x")
    entry = entry_of(src, "/x")
    age(entry)
    assert call(client, "PATCH", "/admin/api-sources/%d" % src["id"], admin, json={"cache_ttl_sec": 0}).status_code == 200
    net.calls.clear()
    body = call(client, "POST", "/admin/cache/refresh", admin, json={"ids": [entry]}).json()
    assert body["failed"] == 1 and "кеширование" in body["errors"][0]["error"] and net.calls == []                # без срока жизни обновлять нечего


def test_refresh_never_creates_a_twin_of_an_entry(client, admin, src, net):
    put(src, "/moved", page=1)
    put(src, "/long/" + "a" * 1100)                                                                              # адрес длиннее 1000 знаков в записи обрезается
    put(src, "/odd", page=1)
    moved, long_, odd = (entry_of(src, p) for p in ("/moved", "/long/", "/odd"))
    sql("UPDATE api_cache SET request_params = '{\"page\": 99}' WHERE id = %s", odd)                                # параметры записи не совпадают с ключом
    assert len(row("SELECT request_url FROM api_cache WHERE id = %s", long_)[0]) == 1000
    net.calls.clear()
    count = scalar("SELECT count(*) FROM api_cache WHERE api_source_id = %s", src["id"])
    body = call(client, "POST", "/admin/cache/refresh", admin, json={"ids": [moved, long_, odd]}).json()
    assert (body["refreshed"], body["failed"]) == (1, 2) and len(net.calls) == 1                                  # обновилась только честная запись
    reasons = {e["id"]: e["error"] for e in body["errors"]}
    assert set(reasons) == {long_, odd} and all("не удалось восстановить" in r for r in reasons.values())
    # адрес источника поменяли: старые записи привязаны к прежнему адресу, и обновлять их по новому нельзя
    assert call(client, "PATCH", "/admin/api-sources/%d" % src["id"], admin, json={"base_url": "https://new.example.org/api"}).status_code == 200
    net.calls.clear()
    moved_body = call(client, "POST", "/admin/cache/refresh", admin, json={"ids": [moved]}).json()
    assert moved_body["failed"] == 1 and "адрес источника изменился" in moved_body["errors"][0]["error"] and net.calls == []
    assert scalar("SELECT count(*) FROM api_cache WHERE api_source_id = %s", src["id"]) == count                    # «двойников» не появилось


def test_refresh_follows_the_common_client_rules(client, admin, make_source, net):
    """Обновление идёт тем же клиентом, что и боевые запросы: ключ и подпись добавляются при вызове, частота ограничена, повторы — по настройкам."""
    src = make_source(auth_type="api_key", api_key=KEY, user_agent="Cache/1.0", rate_limit_per_sec=1, retry_count=2, retry_delay_ms=500)
    for path in ("/a", "/b"):
        put(src, path)
    ids = [entry_of(src, "/a"), entry_of(src, "/b")]
    assert all(KEY not in url for (url,) in sql("SELECT request_url FROM api_cache WHERE api_source_id = %s", src["id"]).fetchall())   # в записях ключа нет
    net.calls.clear()
    net.slept.clear()
    body = call(client, "POST", "/admin/cache/refresh", admin, json={"ids": ids}).json()
    assert body["refreshed"] == 2
    assert all(c["params"].get("apikey") == KEY and c["headers"]["User-Agent"] == "Cache/1.0" for c in net.calls)
    # лимит 1 запрос в секунду: паузы в тесте не ждутся, а только записываются, поэтому «слоты» накапливаются — каждый следующий
    # запрос получает паузу ровно на секунду длиннее предыдущей
    assert len(net.slept) == 2 and 0 < net.slept[0] and net.slept[1] - net.slept[0] == pytest.approx(1.0, abs=0.3)
    net.calls.clear()
    net.rules.clear()
    net.default = fail(500)
    flaky = call(client, "POST", "/admin/cache/refresh", admin, json={"ids": [ids[0]]}).json()
    assert flaky["failed"] == 1 and len(net.calls) == 3                                                           # 1 попытка + 2 повтора, как у боевого запроса


def test_refresh_accepts_unknown_ids_and_sources(client, admin, src, net):
    mark = audit_mark()
    body = call(client, "POST", "/admin/cache/refresh", admin, json={"ids": [99999998, 99999999]}).json()
    assert (body["selected"], body["processed"], body["refreshed"], body["failed"], body["remaining"], body["errors"]) == (0, 0, 0, 0, 0, [])
    assert audit_after(mark, "sync") == []                                                                        # ничего не делали — записывать нечего
    assert call(client, "POST", "/admin/cache/refresh", admin, json={"source_id": 99999999}).status_code == 404
    assert net.calls == []


# ---------------------------------------------------------------- автообновление по расписанию

def test_auto_refresh_updates_used_stale_entries_on_schedule(client, admin, make_source, net):
    src = make_source(auto_sync_enabled=True, sync_interval_min=1, retry_count=0, rate_limit_per_sec=100)
    code = src["code"]
    assert code not in api_cache.SUPPORTED                                                                         # у KudaGo своя загрузка; этот источник — без неё
    for path in ("/used", "/unused", "/fresh"):
        put(src, path)
    assert put(src, "/used").from_cache and put(src, "/fresh").from_cache                                          # «пользовались»: были обращения после получения
    used, unused, fresh = (entry_of(src, p) for p in ("/used", "/unused", "/fresh"))
    age(used)
    age(unused)
    sql("UPDATE api_cache SET last_hit_at = now() - interval '90 minutes' WHERE id = %s", used)
    net.calls.clear()
    net.when("/used", ok({"v": "renewed"}))
    mark = audit_mark()
    assert code in api_cache.auto_refresh_tick()
    assert [c["url"].replace(src["base_url"], "") for c in net.calls] == ["/used"]                                  # лишнего источнику не отправлено
    assert entry_row(used)[1] == {"v": "renewed"} and entry_row(used)[3] > ago(minutes=-59)
    assert entry_row(unused)[3] < ago(minutes=30) and entry_row(fresh)[3] > ago(minutes=-59)                        # неиспользуемая осталась стареть
    last_sync = scalar("SELECT last_sync_at FROM api_source WHERE id = %s", src["id"])
    assert last_sync is not None and last_sync > ago(minutes=1)
    (user_id, severity, new), = audit_after(mark, "sync")
    assert user_id is None and severity == "info" and new == {"source": code, "automatic": True, "refreshed": 1, "failed": 0}
    net.calls.clear()
    assert code not in api_cache.auto_refresh_tick()                                                               # срок ещё не подошёл
    assert net.calls == []
    assert code in api_cache.auto_refresh_tick(now=last_sync + timedelta(seconds=61))                              # через интервал — снова проход
    assert net.calls == [] and scalar("SELECT last_sync_at FROM api_source WHERE id = %s", src["id"]) >= last_sync    # делать нечего, но расписание сдвинулось


def test_auto_refresh_does_not_hammer_a_source_that_is_down(client, admin, make_source, net):
    src = make_source(auto_sync_enabled=True, sync_interval_min=1, retry_count=0)
    put(src, "/x")
    entry = entry_of(src, "/x")
    age(entry)
    sql("UPDATE api_cache SET last_hit_at = now() - interval '90 minutes' WHERE id = %s", entry)
    net.rules.clear()
    net.default = TransportError("источник лежит")
    net.calls.clear()
    mark = audit_mark()
    assert src["code"] in api_cache.auto_refresh_tick()
    assert len(net.calls) == 1 and entry_row(entry)[3] < ago(minutes=30)                                           # не вышло: старая копия на месте
    assert src["code"] not in api_cache.auto_refresh_tick() and len(net.calls) == 1                                # и повторять каждую минуту не будем
    (user_id, severity, new), = audit_after(mark, "sync")
    assert severity == "warning" and new["failed"] == 1 and new["refreshed"] == 0


def test_auto_refresh_skips_what_is_not_scheduled(client, admin, make_source, net, monkeypatch):
    off = make_source(auto_sync_enabled=False)
    paused = make_source(auto_sync_enabled=True, sync_interval_min=1, is_enabled=False)
    loader = make_source(auto_sync_enabled=True, sync_interval_min=1)
    monkeypatch.setattr(api_cache, "SUPPORTED", set(api_cache.SUPPORTED) | {loader["code"]})                       # у этого источника есть загрузчик
    for source in (off, paused, loader):
        entry = add_entry(source["id"], expires=ago(hours=1), last_hit=ago(minutes=5), fetched=ago(hours=2))
        assert entry
    handled = api_cache.auto_refresh_tick()
    assert not {off["code"], paused["code"], loader["code"]} & set(handled) and net.calls == []
    assert scalar("SELECT count(last_sync_at) FROM api_source WHERE id = ANY(%s)", [off["id"], paused["id"], loader["id"]]) == 0


def test_scheduler_wrapper_survives_a_failing_pass(monkeypatch, caplog):
    from app.jobs import maintenance

    def boom(*args, **kwargs):
        raise RuntimeError("сбой прохода")

    monkeypatch.setattr(api_cache, "auto_refresh_tick", boom)
    maintenance.tick_cache_refresh()                                                                               # исключение не должно убить задание планировщика
    assert any("автообновления кеша" in r.getMessage() for r in caplog.records)


def test_scheduler_runs_the_cache_refresh_job(settings):
    from app.jobs.scheduler import JobScheduler

    scheduler = JobScheduler(settings)
    scheduler.start()
    try:
        jobs = {j["id"]: j for j in scheduler.jobs()}
        assert jobs["cache_refresh"]["every_sec"] == 60 and jobs["cache_refresh"]["next_run_at"] is not None
        assert {"maintenance", "views", "auto_sync", "cache_refresh", "scheduled_exports"} <= set(jobs)               # остальные задания на месте
    finally:
        scheduler.stop()
