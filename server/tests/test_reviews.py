"""Отзывы и модерация (методы 58–63): покупка и начало мероприятия, возврат на модерацию после правки, рейтинг,
решение модератора, уведомления, защита от решения «вслепую»."""
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.conftest import API, add_review, buy_ticket, call, db, notifications_of, scalar

TEXT = "Прекрасное мероприятие: звук, площадка и организация на высоте, обязательно придём снова."
OTHER_TEXT = "После второго посещения впечатление только укрепилось: всё по-прежнему очень достойно."


@pytest.fixture()
def stage(make_user, make_venue, make_event, make_ticket_type):
    """Идущее сейчас мероприятие (отзыв уже можно писать) и будущее (ещё нельзя)."""
    org = make_user("organizer")
    venue = make_venue()
    started = make_event(org["id"], venue["id"], title="Идёт " + uuid.uuid4().hex[:6], start_in_hours=-2, duration_hours=6)
    future = make_event(org["id"], venue["id"], title="Будет " + uuid.uuid4().hex[:6], start_in_hours=48)
    return {"org": org, "venue": venue, "started": started, "future": future,
            "started_type": make_ticket_type(started), "future_type": make_ticket_type(future)}


@pytest.fixture()
def reviewer(make_user, stage):
    """Покупатель билета на идущее мероприятие."""
    user = make_user()
    buy_ticket(user["id"], stage["started_type"])
    return user


def put_review(client, user, event_id, rating=5, content=TEXT, **kw):
    return call(client, "PUT", "/events/%d/reviews/me" % event_id, user, json={"rating": rating, "content": content}, **kw)


def rating_of(event_id):
    avg, count = db(lambda c: c.exec_driver_sql("SELECT rating_avg, rating_count FROM event WHERE id = %s", (event_id,)).fetchone())
    return (float(avg) if avg is not None else None), count


def decide(client, moderator, review_id, decision, reason=None, **kw):
    body = {"decision": decision}
    if reason is not None:
        body["reason"] = reason
    return call(client, "POST", "/moderation/reviews/%d/decision" % review_id, moderator, json=body, **kw)


# ---------------------------------------------------------------- доступ

@pytest.mark.parametrize("method,path", [
    ("GET", "/me/reviews"), ("PUT", "/events/1/reviews/me"), ("DELETE", "/events/1/reviews/me"),
    ("GET", "/moderation/reviews"), ("GET", "/moderation/reviews/1"), ("POST", "/moderation/reviews/1/decision"),
])
def test_review_methods_require_login(client, method, path):
    assert client.request(method, API + path).status_code == 401


def test_moderation_is_closed_to_user_and_organizer(client, make_user, stage, reviewer):
    review = put_review(client, reviewer, stage["started"]).json()
    for user in (make_user(), stage["org"]):
        assert call(client, "GET", "/moderation/reviews", user).status_code == 403
        assert call(client, "GET", "/moderation/reviews/%d" % review["id"], user).status_code == 403
        assert decide(client, user, review["id"], "approved").status_code == 403
    assert call(client, "GET", "/moderation/reviews", make_user("moderator")).status_code == 200
    assert call(client, "GET", "/moderation/reviews", make_user("admin")).status_code == 200


# ---------------------------------------------------------------- создание отзыва

def test_review_requires_purchase_and_started_event(client, make_user, stage):
    stranger = make_user()
    r = put_review(client, stranger, stage["started"])
    assert r.status_code == 403 and r.json()["code"] == "UA020"
    for status in ("new", "refunded", "cancelled"):          # заказ не оплачен или закрыт — это не покупка
        user = make_user()
        buy_ticket(user["id"], stage["started_type"], status=status)
        assert put_review(client, user, stage["started"]).json()["code"] == "UA020", status
    early = make_user()
    buy_ticket(early["id"], stage["future_type"])
    r = put_review(client, early, stage["future"])
    assert r.status_code == 409 and r.json()["code"] == "UA021"
    assert scalar("SELECT count(*) FROM review WHERE event_id IN (%s, %s)", stage["started"], stage["future"]) == 0


def test_review_for_unknown_or_draft_event(client, make_user, stage, make_event):
    user = make_user()
    assert put_review(client, user, 987654321).status_code == 404
    draft = make_event(stage["org"]["id"], stage["venue"]["id"], status="draft")
    assert put_review(client, user, draft).status_code == 404
    assert call(client, "DELETE", "/events/987654321/reviews/me", user).status_code == 404


def test_review_validation(client, reviewer, stage):
    def bad(rating=5, content=TEXT):
        r = put_review(client, reviewer, stage["started"], rating, content)
        assert r.status_code == 422, (rating, content[:30])
        return r.json()

    for rating in (0, 6, -1):
        assert any(e["field"].endswith("rating") for e in bad(rating)["errors"])
    assert any(e["field"].endswith("content") for e in bad(content="Коротко")["errors"])
    bad(content=" " * 30 + "мало")                       # пробелы не засчитываются
    bad(content="а" * 1001)
    assert call(client, "PUT", "/events/%d/reviews/me" % stage["started"], reviewer, json={"rating": "five", "content": TEXT}).status_code == 422
    assert call(client, "PUT", "/events/%d/reviews/me" % stage["started"], reviewer, json={"content": TEXT}).status_code == 422
    assert scalar("SELECT count(*) FROM review WHERE user_id = %s", reviewer["id"]) == 0
    assert put_review(client, reviewer, stage["started"], 1, "а" * 20).status_code == 201
    assert put_review(client, reviewer, stage["started"], 5, "а" * 1000).status_code == 200          # границы допустимы


def test_new_review_goes_to_moderation(client, reviewer, stage):
    r = put_review(client, reviewer, stage["started"], 4)
    assert r.status_code == 201, r.text
    body = r.json()
    assert r.headers["location"] == "/api/v1/events/%d/reviews/me" % stage["started"]
    assert body["status"] == "pending" and body["rating"] == 4 and body["content"] == TEXT
    assert body["reject_reason"] is None and body["moderated_at"] is None and body["event_id"] == stage["started"]
    assert body["event"]["id"] == stage["started"] and body["event"]["venue_name"] == stage["venue"]["name"]
    assert rating_of(stage["started"]) == (None, 0)              # неодобренный отзыв в рейтинг не входит
    public = call(client, "GET", "/events/%d/reviews" % stage["started"], reviewer).json()
    assert public["total"] == 0


def test_repeated_put_updates_instead_of_duplicating(client, reviewer, stage):
    first = put_review(client, reviewer, stage["started"], 3).json()
    again = put_review(client, reviewer, stage["started"], 5, OTHER_TEXT)
    assert again.status_code == 200 and again.json()["id"] == first["id"]
    assert again.json()["rating"] == 5 and again.json()["content"] == OTHER_TEXT
    assert scalar("SELECT count(*) FROM review WHERE user_id = %s AND event_id = %s", reviewer["id"], stage["started"]) == 1


def test_parallel_double_submit_creates_one_review(client, reviewer, stage):
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(lambda _: put_review(client, reviewer, stage["started"]), range(5)))
    assert sorted(r.status_code for r in results) == [200] * 4 + [201], [r.text[:100] for r in results]
    assert len({r.json()["id"] for r in results}) == 1
    assert scalar("SELECT count(*) FROM review WHERE user_id = %s", reviewer["id"]) == 1


# ---------------------------------------------------------------- правка и рейтинг

def test_edit_after_approval_returns_to_moderation(client, make_user, stage, reviewer):
    moderator = make_user("moderator")
    review = put_review(client, reviewer, stage["started"], 4).json()
    assert decide(client, moderator, review["id"], "approved").status_code == 200
    assert rating_of(stage["started"]) == (4.0, 1)
    unchanged = put_review(client, reviewer, stage["started"], 4, TEXT)
    assert unchanged.status_code == 200 and unchanged.json()["status"] == "approved"     # без правок модерация не повторяется
    edited = put_review(client, reviewer, stage["started"], 2, OTHER_TEXT).json()
    assert edited["status"] == "pending" and edited["moderated_at"] is None and edited["reject_reason"] is None
    assert rating_of(stage["started"]) == (None, 0)                                       # правленый отзыв из рейтинга ушёл
    assert decide(client, moderator, review["id"], "approved").status_code == 200
    assert rating_of(stage["started"]) == (2.0, 1)


def test_edit_after_rejection_returns_to_moderation(client, make_user, stage, reviewer):
    moderator = make_user("moderator")
    review = put_review(client, reviewer, stage["started"]).json()
    assert decide(client, moderator, review["id"], "rejected", "Есть нецензурная лексика").status_code == 200
    mine = call(client, "GET", "/me/reviews", reviewer).json()["items"][0]
    assert mine["status"] == "rejected" and mine["reject_reason"] == "Есть нецензурная лексика" and mine["moderated_at"]
    fixed = put_review(client, reviewer, stage["started"], 5, OTHER_TEXT).json()
    assert fixed["status"] == "pending" and fixed["reject_reason"] is None
    assert decide(client, moderator, review["id"], "approved").status_code == 200


def test_rating_is_average_of_approved_reviews(client, make_user, stage):
    moderator = make_user("moderator")
    for rating in (5, 4, 2):
        user = make_user()
        buy_ticket(user["id"], stage["started_type"])
        review = put_review(client, user, stage["started"], rating).json()
        decide(client, moderator, review["id"], "approved")
    pending_user = make_user()
    buy_ticket(pending_user["id"], stage["started_type"])
    put_review(client, pending_user, stage["started"], 1)
    assert rating_of(stage["started"]) == (3.67, 3)
    card = call(client, "GET", "/events/%d" % stage["started"]).json()
    assert card["reviews"]["rating_count"] == 3 and card["reviews"]["distribution"]["5"] == 1


# ---------------------------------------------------------------- мои отзывы

def test_my_reviews_list(client, make_user, stage, reviewer, make_event, make_ticket_type):
    other_event = make_event(stage["org"]["id"], stage["venue"]["id"], title="Второе " + uuid.uuid4().hex[:6], start_in_hours=-5, duration_hours=8)
    buy_ticket(reviewer["id"], make_ticket_type(other_event))
    first = put_review(client, reviewer, stage["started"], 5).json()
    second = put_review(client, reviewer, other_event, 2, OTHER_TEXT).json()
    decide(client, make_user("moderator"), first["id"], "approved")
    stranger = make_user()
    mine = call(client, "GET", "/me/reviews", reviewer).json()
    assert mine["total"] == 2 and [r["id"] for r in mine["items"]] == [second["id"], first["id"]]
    assert all(r["event"]["title"] and r["event"]["start_at"] for r in mine["items"])
    only = lambda **p: [r["id"] for r in call(client, "GET", "/me/reviews", reviewer, params=p).json()["items"]]
    assert only(status="approved") == [first["id"]] and only(status="pending") == [second["id"]]
    assert sorted(only(status="approved,pending")) == sorted([first["id"], second["id"]])
    assert only(sort="rating") == [second["id"], first["id"]] and only(sort="-rating") == [first["id"], second["id"]]
    assert call(client, "GET", "/me/reviews", reviewer, params={"status": "bogus"}).status_code == 422
    assert call(client, "GET", "/me/reviews", stranger).json()["total"] == 0


def test_delete_review_is_soft_and_recounts_rating(client, make_user, stage, reviewer):
    moderator = make_user("moderator")
    review = put_review(client, reviewer, stage["started"], 3).json()
    decide(client, moderator, review["id"], "approved")
    assert rating_of(stage["started"]) == (3.0, 1)
    assert call(client, "DELETE", "/events/%d/reviews/me" % stage["started"], reviewer).status_code == 204
    assert scalar("SELECT deleted_at IS NOT NULL FROM review WHERE id = %s", review["id"]) is True
    assert rating_of(stage["started"]) == (None, 0)
    assert call(client, "GET", "/me/reviews", reviewer).json()["total"] == 0
    assert call(client, "GET", "/events/%d/reviews" % stage["started"]).json()["total"] == 0
    assert call(client, "DELETE", "/events/%d/reviews/me" % stage["started"], reviewer).status_code == 404       # повторно — нет
    assert call(client, "GET", "/moderation/reviews/%d" % review["id"], moderator).status_code == 404
    again = put_review(client, reviewer, stage["started"], 5)                                            # можно написать заново
    assert again.status_code == 201 and again.json()["id"] != review["id"] and again.json()["status"] == "pending"


def test_public_list_shows_only_approved(client, make_user, stage, reviewer):
    review = put_review(client, reviewer, stage["started"], 5).json()
    path = "/events/%d/reviews" % stage["started"]
    assert call(client, "GET", path).json()["total"] == 0
    decide(client, make_user("moderator"), review["id"], "approved")
    page = call(client, "GET", path, reviewer).json()
    assert page["total"] == 1 and page["items"][0]["is_mine"] is True and page["items"][0]["content"] == TEXT
    assert call(client, "GET", path).json()["items"][0]["is_mine"] is False
    decide(client, make_user("moderator"), review["id"], "rejected", "Передумали публиковать")
    assert call(client, "GET", path).json()["total"] == 0


# ---------------------------------------------------------------- очередь модерации

def test_queue_lists_pending_oldest_first(client, make_user, stage):
    moderator = make_user("moderator")
    made = []
    for n in range(3):
        user = make_user()
        buy_ticket(user["id"], stage["started_type"])
        made.append(put_review(client, user, stage["started"], 3 + n % 2).json()["id"])
        db(lambda c: c.exec_driver_sql("UPDATE review SET created_at = now() - make_interval(mins => %s) WHERE id = %s", (10 - n, made[-1])))
    queue = call(client, "GET", "/moderation/reviews", moderator, params={"event_id": stage["started"]}).json()
    assert [r["id"] for r in queue["items"]] == made and queue["total"] == 3
    item = queue["items"][0]
    assert item["status"] == "pending" and item["author"]["login"] and item["author"]["full_name"] and item["event"]["title"]
    assert {"id", "rating", "content", "created_at", "updated_at", "moderator_name"} <= set(item)
    newest = call(client, "GET", "/moderation/reviews", moderator, params={"event_id": stage["started"], "sort": "-created_at"}).json()
    assert [r["id"] for r in newest["items"]] == made[::-1]
    decide(client, moderator, made[0], "approved")
    decide(client, moderator, made[1], "rejected", "Не по теме мероприятия")
    only = lambda **p: [r["id"] for r in call(client, "GET", "/moderation/reviews", moderator, params={"event_id": stage["started"], **p}).json()["items"]]
    assert only() == [made[2]] and only(status="approved") == [made[0]] and only(status="rejected") == [made[1]]
    assert sorted(only(status="all")) == sorted(made) and sorted(only(status="approved,rejected")) == sorted(made[:2])
    history = call(client, "GET", "/moderation/reviews", moderator, params={"event_id": stage["started"], "status": "approved"}).json()["items"][0]
    assert history["moderator_name"] == "Тест Пользователь" and history["moderated_at"]
    assert only(date_from="2999-01-01") == [] and len(only(date_from="2000-01-01", date_to="2999-12-31")) == 1
    paged = call(client, "GET", "/moderation/reviews", moderator, params={"event_id": stage["started"], "status": "all", "page_size": 2, "page": 2}).json()
    assert paged["pages"] == 2 and len(paged["items"]) == 1
    assert call(client, "GET", "/moderation/reviews", moderator, params={"status": "bogus"}).status_code == 422
    assert call(client, "GET", "/moderation/reviews", moderator, params={"sort": "author"}).status_code == 422


def test_moderation_detail_has_context(client, make_user, stage, reviewer, make_event, make_ticket_type):
    moderator = make_user("moderator")
    earlier = make_event(stage["org"]["id"], stage["venue"]["id"], start_in_hours=-9, duration_hours=2)
    buy_ticket(reviewer["id"], make_ticket_type(earlier))
    add_review(reviewer["id"], earlier, rating=4, status="approved", moderator_id=moderator["id"])
    buy_ticket(reviewer["id"], stage["started_type"], quantity=2)           # второй заказ на то же мероприятие
    review = put_review(client, reviewer, stage["started"], 5).json()
    r = call(client, "GET", "/moderation/reviews/%d" % review["id"], moderator)
    assert r.status_code == 200 and r.headers["etag"]
    body = r.json()
    assert body["content"] == TEXT and body["author"]["id"] == reviewer["id"] and body["status"] == "pending"
    assert body["author_stats"]["reviews_total"] == 2 and body["author_stats"]["reviews_approved"] == 1
    assert body["author_stats"]["reviews_pending"] == 1 and body["author_stats"]["reviews_rejected"] == 0
    assert body["purchase"] == {"verified": True, "orders": 2, "tickets": 3}
    assert body["event"]["id"] == stage["started"] and body["event"]["venue_name"] == stage["venue"]["name"] and body["event"]["rating_count"] == 0
    assert body["allowed_decisions"] == ["approved", "rejected"]
    assert call(client, "GET", "/moderation/reviews/987654321", moderator).status_code == 404


# ---------------------------------------------------------------- решения

def test_approval_notifies_author_and_updates_rating(client, make_user, stage, reviewer):
    moderator = make_user("moderator")
    review = put_review(client, reviewer, stage["started"], 5).json()
    r = decide(client, moderator, review["id"], "approved")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "approved" and body["moderated_at"] and body["reject_reason"] is None
    assert scalar("SELECT moderated_by FROM review WHERE id = %s", review["id"]) == moderator["id"]
    assert rating_of(stage["started"]) == (5.0, 1)
    [(title, _, event_id, _)] = notifications_of(reviewer["id"], "review_moderated")
    assert title == "Ваш отзыв опубликован" and event_id == stage["started"]
    again = decide(client, moderator, review["id"], "approved")                      # повтор безопасен и без второго уведомления
    assert again.status_code == 200 and len(notifications_of(reviewer["id"], "review_moderated")) == 1


def test_rejection_requires_reason(client, make_user, stage, reviewer):
    moderator = make_user("moderator")
    review = put_review(client, reviewer, stage["started"]).json()
    for reason in (None, "", "   ", "мало"):
        r = decide(client, moderator, review["id"], "rejected", reason)
        assert r.status_code == 422 and r.json()["errors"][0]["field"].endswith("reason"), reason
    assert decide(client, moderator, review["id"], "rejected", "а" * 201).status_code == 422
    assert decide(client, moderator, review["id"], "maybe").status_code == 422
    assert scalar("SELECT status::text FROM review WHERE id = %s", review["id"]) == "pending"
    r = decide(client, moderator, review["id"], "rejected", "  Оскорбления в адрес организатора  ")
    assert r.status_code == 200 and r.json()["status"] == "rejected" and r.json()["reject_reason"] == "Оскорбления в адрес организатора"
    [(title, body, _, _)] = notifications_of(reviewer["id"], "review_moderated")
    assert title == "Ваш отзыв отклонён" and body == "Оскорбления в адрес организатора"
    assert rating_of(stage["started"]) == (None, 0)


def test_decision_state_rules(client, make_user, stage, reviewer):
    moderator = make_user("moderator")
    review = put_review(client, reviewer, stage["started"], 4).json()
    assert decide(client, moderator, review["id"], "approved").status_code == 200
    assert decide(client, moderator, review["id"], "rejected", "Выяснилось, что отзыв заказной").status_code == 200   # одобренный можно отклонить
    assert rating_of(stage["started"]) == (None, 0)
    r = decide(client, moderator, review["id"], "approved")
    assert r.status_code == 409 and r.json()["code"] == "UA010"                    # отклонённый одобряется только после правки автором
    assert scalar("SELECT status::text FROM review WHERE id = %s", review["id"]) == "rejected"
    assert call(client, "GET", "/moderation/reviews/%d" % review["id"], moderator).json()["allowed_decisions"] == []
    assert decide(client, moderator, 987654321, "approved").status_code == 404


def test_author_cannot_moderate_own_review(client, make_user, stage):
    moderator = make_user("moderator")
    buy_ticket(moderator["id"], stage["started_type"])
    review = put_review(client, moderator, stage["started"]).json()
    r = decide(client, moderator, review["id"], "approved")
    assert r.status_code == 403 and r.json()["code"] == "own_review"
    assert call(client, "GET", "/moderation/reviews/%d" % review["id"], moderator).json()["allowed_decisions"] == []
    assert decide(client, make_user("moderator"), review["id"], "approved").status_code == 200


def test_decision_with_stale_version_is_refused(client, make_user, stage, reviewer):
    moderator = make_user("moderator")
    review = put_review(client, reviewer, stage["started"], 4).json()
    seen = call(client, "GET", "/moderation/reviews/%d" % review["id"], moderator)
    etag = seen.headers["etag"]
    put_review(client, reviewer, stage["started"], 4, OTHER_TEXT)                      # автор успел поправить текст
    r = decide(client, moderator, review["id"], "approved", headers={**moderator["h"], "If-Match": etag})
    assert r.status_code == 412 and r.json()["code"] == "precondition_failed" and r.headers["etag"] != etag
    assert scalar("SELECT status::text FROM review WHERE id = %s", review["id"]) == "pending"
    fresh = call(client, "GET", "/moderation/reviews/%d" % review["id"], moderator).headers["etag"]
    assert decide(client, moderator, review["id"], "approved", headers={**moderator["h"], "If-Match": fresh}).status_code == 200
    # без заголовка и со звёздочкой решение применяется как обычно
    second = put_review(client, reviewer, stage["started"], 3, TEXT).json()
    assert decide(client, moderator, second["id"], "rejected", "Причина отклонения", headers={**moderator["h"], "If-Match": "*"}).status_code == 200
