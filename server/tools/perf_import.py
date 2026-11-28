"""Замер импорта большого файла (приёмочный сценарий ПТ-20): время, скорость, прогресс и пиковая память сервера.

Утилита ведёт себя как клиент: входит в систему, загружает CSV по HTTP, опрашивает задачу (метод 94) и, если указан номер процесса
сервера, следит за его памятью. Запускать нужно на тестовой БД: импорт создаёт столько черновиков, сколько строк в файле.

Пример (сервер уже запущен командой `uvicorn app.main:app`, pid смотрите в диспетчере задач или командой `echo $!`):

    python tools/perf_import.py --url http://127.0.0.1:8000 --login org --password ПАРОЛЬ --venue-id 1 --rows 100000 --pid 12345

Логин — организатор или администратор; площадка с номером --venue-id должна существовать. Память: пиковое значение берётся из
операционной системы (Windows — peak working set через psutil, Linux — VmHWM из /proc); без --pid память не измеряется.
"""
import argparse
import csv
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta

import requests


def peak_memory_mb(pid):
    """Пиковая резидентная память процесса, МБ; None, если измерить нельзя."""
    try:
        import psutil
        info = psutil.Process(pid).memory_info()
        peak = getattr(info, "peak_wset", None)                       # Windows
        if peak:
            return peak / 1048576
    except Exception:
        pass
    try:
        with open("/proc/%d/status" % pid, encoding="utf-8") as fh:  # Linux
            for line in fh:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    try:
        import psutil
        return psutil.Process(pid).memory_info().rss / 1048576
    except Exception:
        return None


def current_memory_mb(pid):
    try:
        import psutil
        return psutil.Process(pid).memory_info().rss / 1048576
    except Exception:
        try:
            with open("/proc/%d/status" % pid, encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("VmRSS:"):
                        return int(line.split()[1]) / 1024
        except OSError:
            return None


def make_file(path, rows, venue_id):
    """CSV из rows строк: названия и время начала уникальны, поэтому повторами строки не считаются."""
    base = datetime.now() + timedelta(days=30)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, delimiter=";")
        writer.writerow(["Название", "Начало", "Площадка", "Категория", "Описание", "Возраст"])
        for i in range(rows):
            start = base + timedelta(minutes=i)
            writer.writerow(["Нагрузочный концерт №%d" % (i + 1), start.strftime("%Y-%m-%d %H:%M"), venue_id, "Концерты",
                             "Проверочное мероприятие для замера скорости импорта, строка %d" % (i + 1), "12+"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--login", required=True)
    parser.add_argument("--password", required=True)
    parser.add_argument("--venue-id", type=int, required=True)
    parser.add_argument("--rows", type=int, default=100000)
    parser.add_argument("--pid", type=int, help="номер процесса сервера для измерения памяти")
    parser.add_argument("--mode", default="valid_only", choices=["valid_only", "all_or_nothing"])
    args = parser.parse_args()

    api = args.url.rstrip("/") + "/api/v1"
    r = requests.post(api + "/auth/login", json={"login": args.login, "password": args.password}, timeout=30)
    if r.status_code != 200 or "access_token" not in r.json():
        sys.exit("Не удалось войти: %s %s" % (r.status_code, r.text[:300]))
    headers = {"Authorization": "Bearer " + r.json()["access_token"]}

    folder = tempfile.mkdtemp(prefix="perf_import_")
    path = os.path.join(folder, "events.csv")
    t0 = time.time()
    make_file(path, args.rows, args.venue_id)
    size_mb = os.path.getsize(path) / 1048576
    print("Файл: %d строк, %.1f МБ, создан за %.1f с" % (args.rows, size_mb, time.time() - t0))

    before = current_memory_mb(args.pid) if args.pid else None
    options = '{"mode": "%s", "delimiter": ";"}' % args.mode
    started = time.time()
    with open(path, "rb") as fh:
        r = requests.post(api + "/import/jobs", headers=headers, files={"file": ("events.csv", fh, "text/csv")}, data={"options": options}, timeout=600)
    if r.status_code != 202:
        sys.exit("Запуск отклонён: %s %s" % (r.status_code, r.text[:500]))
    job_id = r.json()["id"]
    uploaded = time.time()
    print("Загрузка и запуск: %.1f с, задача № %d" % (uploaded - started, job_id))

    samples, peak_seen, write_started = [], 0.0, None
    while True:
        job = requests.get("%s/jobs/%d" % (api, job_id), headers=headers, timeout=30).json()
        now = time.time() - uploaded
        mem = current_memory_mb(args.pid) if args.pid else None
        if mem:
            peak_seen = max(peak_seen, mem)
        if not samples or samples[-1][1:3] != (job["progress_percent"], job["rows_ok"]):
            samples.append((round(now, 1), job["progress_percent"], job["rows_ok"], job["status"]))
        if write_started is None and job["rows_ok"] > 0 and job["status"] == "running" and job["progress_percent"] >= 30:
            write_started = now
        if job["status"] in ("done", "failed", "rolled_back"):
            break
        time.sleep(0.25)
    total = time.time() - uploaded
    print("\nХод выполнения (секунда, %, записано строк, статус):")
    step = max(1, len(samples) // 20)
    for item in samples[::step] + ([samples[-1]] if samples[-1] not in samples[::step] else []):
        print("  %6.1f с   %3d %%   %7d   %s" % item)
    print("\nИтог: статус %s, строк в файле %d, создано %d, с ошибками %d" % (job["status"], job["rows_total"], job["rows_ok"], job["rows_failed"]))
    print("Сообщение сервера: %s" % job.get("message"))
    print("Время выполнения задачи: %.1f с (%.0f строк/с)" % (total, job["rows_total"] / total if total else 0))
    if write_started is not None:
        print("  проверка файла: ~%.1f с, запись: ~%.1f с" % (write_started, total - write_started))
    print("Различных значений прогресса, которые увидел клиент: %d" % len({s[1] for s in samples}))
    if args.pid:
        peak = peak_memory_mb(args.pid)
        print("Память сервера: до импорта %.0f МБ, пик по данным ОС %s, пик по замерам во время работы %.0f МБ"
              % (before or 0, "%.0f МБ" % peak if peak else "—", peak_seen))
        print("Требование ПТ-20: не более 500 МБ — %s" % ("выполнено" if (peak or peak_seen) <= 500 else "НЕ выполнено"))
    ok = job["status"] == "done" and job["rows_ok"] == args.rows
    print("\nПТ-20: %s" % ("пройден" if ok else "НЕ пройден"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
