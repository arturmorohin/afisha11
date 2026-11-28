"""Замер выгрузки большого объёма (приёмочный сценарий ПТ-23): время, скорость, прогресс, отмена и повторный запуск.

Утилита ведёт себя как клиент: входит в систему, при необходимости догружает мероприятия импортом (чтобы у организатора было не
меньше --rows строк), запускает выгрузку, опрашивает задачу (метод 94), следит за памятью сервера и проверяет три вещи сценария:

  1. выгрузка --rows строк доходит до конца, прогресс растёт, файл скачивается и содержит все строки;
  2. отмена посреди выгрузки переводит задачу в «failed» (`failed` в API), файла у неё нет;
  3. повторный запуск после отмены завершается успешно.

Пример (сервер уже запущен командой `uvicorn app.main:app`, pid — по диспетчеру задач или `echo $!`):

    python tools/perf_export.py --url http://127.0.0.1:8000 --login org --password ПАРОЛЬ --venue-id 1 --rows 50000 --pid 12345

Логин — организатор (выгружаются его мероприятия) или администратор (все). Запускать нужно на тестовой БД: недостающие строки
создаются как черновики. Память: пик берётся у операционной системы (Windows — через psutil, Linux — VmHWM из /proc).
"""
import argparse
import os
import sys
import tempfile
import time

import requests

from perf_import import current_memory_mb, make_file, peak_memory_mb

TERMINAL = ("done", "failed", "rolled_back")
COLUMNS = ["id", "title", "status", "start_at", "venue_name", "category_name", "tickets_total", "tickets_sold", "revenue", "created_at"]


def login(api, args):
    r = requests.post(api + "/auth/login", json={"login": args.login, "password": args.password}, timeout=30)
    if r.status_code != 200 or "access_token" not in r.json():
        sys.exit("Не удалось войти: %s %s" % (r.status_code, r.text[:300]))
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def wait_import(api, headers, job_id):
    while True:
        job = requests.get("%s/jobs/%d" % (api, job_id), headers=headers, timeout=30).json()
        if job["status"] in TERMINAL:
            return job
        time.sleep(0.5)


def ensure_rows(api, headers, args):
    """Догружает мероприятия импортом, пока у пользователя не станет --rows строк для выгрузки."""
    body = {"entity_type": "event", "columns": ["id"], "preview": True}
    have = requests.post(api + "/export/jobs", headers=headers, json=body, timeout=60).json()["rows_total"]
    print("Мероприятий у пользователя: %d, нужно не меньше %d" % (have, args.rows))
    if have >= args.rows:
        return
    missing = args.rows - have
    path = os.path.join(tempfile.mkdtemp(prefix="perf_export_"), "events.csv")
    make_file(path, missing, args.venue_id)
    with open(path, "rb") as fh:
        r = requests.post(api + "/import/jobs", headers=headers, files={"file": ("events.csv", fh, "text/csv")},
                          data={"options": '{"mode": "valid_only", "delimiter": ";"}'}, timeout=600)
    if r.status_code != 202:
        sys.exit("Не удалось догрузить строки импортом: %s %s" % (r.status_code, r.text[:500]))
    started = time.time()
    job = wait_import(api, headers, r.json()["id"])
    print("Догружено строк: %d за %.1f с (статус %s)" % (job["rows_ok"], time.time() - started, job["status"]))


def start(api, headers, args):
    r = requests.post(api + "/export/jobs", headers=headers, json={"entity_type": "event", "columns": COLUMNS, "format": args.format}, timeout=60)
    if r.status_code != 202:
        sys.exit("Запуск отклонён: %s %s" % (r.status_code, r.text[:500]))
    return r.json()["id"]


def follow(api, headers, job_id, pid, stop_at=None):
    """Опрашивает задачу до конца (или до stop_at процентов). Возвращает (задача, наблюдения, пиковая память по замерам)."""
    samples, peak_seen, begun = [], 0.0, time.time()
    while True:
        job = requests.get("%s/jobs/%d" % (api, job_id), headers=headers, timeout=30).json()
        mem = current_memory_mb(pid) if pid else None
        peak_seen = max(peak_seen, mem or 0)
        if not samples or samples[-1][1:3] != (job["progress_percent"], job["rows_ok"]):
            samples.append((round(time.time() - begun, 1), job["progress_percent"], job["rows_ok"], job["status"]))
        if job["status"] in TERMINAL or (stop_at is not None and job["status"] == "running" and job["progress_percent"] >= stop_at):
            return job, samples, peak_seen
        time.sleep(0.05)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--login", required=True)
    parser.add_argument("--password", required=True)
    parser.add_argument("--venue-id", type=int, required=True, help="площадка для недостающих мероприятий")
    parser.add_argument("--rows", type=int, default=50000)
    parser.add_argument("--format", default="csv", choices=["csv", "xlsx", "json"])
    parser.add_argument("--pid", type=int, help="номер процесса сервера для измерения памяти")
    args = parser.parse_args()
    api = args.url.rstrip("/") + "/api/v1"
    headers = login(api, args)
    ensure_rows(api, headers, args)
    before = current_memory_mb(args.pid) if args.pid else None
    ok = True

    print("\n1. Выгрузка %d строк (%s, %d столбцов)" % (args.rows, args.format, len(COLUMNS)))
    t0 = time.time()
    job_id = start(api, headers, args)
    job, samples, peak_seen = follow(api, headers, job_id, args.pid)
    total = time.time() - t0
    step = max(1, len(samples) // 12)
    for item in samples[::step] + ([samples[-1]] if samples[-1] not in samples[::step] else []):
        print("  %6.1f с   %3d %%   %7d   %s" % item)
    print("  статус %s, строк %d из %d, время %.1f с (%.0f строк/с)" % (job["status"], job["rows_ok"], job["rows_total"], total, job["rows_total"] / total))
    print("  значений прогресса, которые увидел клиент: %d" % len({s[1] for s in samples}))
    r = requests.get("%s/jobs/%d/file" % (api, job_id), headers=headers, timeout=600)
    lines = r.content.count(b"\n") if args.format == "csv" else None
    print("  файл: %.1f МБ%s" % (len(r.content) / 1048576, ", строк в файле (без заголовка) %d" % (lines - 1) if lines else ""))
    ok &= job["status"] == "done" and r.status_code == 200 and (lines is None or lines - 1 >= job["rows_total"])

    print("\n2. Отмена посреди выгрузки")
    job_id = start(api, headers, args)
    job, samples, _ = follow(api, headers, job_id, args.pid, stop_at=15)
    if job["status"] in TERMINAL:
        print("  выгрузка успела завершиться до отмены (быстрый сервер): увеличьте --rows, чтобы поймать её на середине")
    else:
        requests.post("%s/jobs/%d/cancel" % (api, job_id), headers=headers, timeout=30)
        job, _, _ = follow(api, headers, job_id, args.pid)
        gone = requests.get("%s/jobs/%d/file" % (api, job_id), headers=headers, timeout=30).status_code == 404
        print("  отмена на %d %%: статус %s, файла нет: %s, сообщение: %s" % (samples[-1][1], job["status"], "да" if gone else "НЕТ", job.get("message")))
        ok &= job["status"] == "failed" and gone and not job["has_file"]

    print("\n3. Повторный запуск после отмены")
    t0 = time.time()
    job_id = start(api, headers, args)
    job, samples, peak2 = follow(api, headers, job_id, args.pid)
    print("  статус %s, строк %d, время %.1f с" % (job["status"], job["rows_ok"], time.time() - t0))
    ok &= job["status"] == "done"

    if args.pid:
        peak = peak_memory_mb(args.pid)
        print("\nПамять сервера: до выгрузки %.0f МБ, пик по данным ОС %s, пик по замерам во время работы %.0f МБ"
              % (before or 0, "%.0f МБ" % peak if peak else "—", max(peak_seen, peak2)))
    print("\nПТ-23: %s" % ("пройден" if ok else "НЕ пройден"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
