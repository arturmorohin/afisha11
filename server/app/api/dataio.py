"""Шаблоны, импорт, экспорт и фоновые задачи (приложение Г.9, методы 84–97; экраны F28, F29, F41).

Права. Всё в этом разделе — для организатора и администратора (уровень «O»); организатору доступны только его шаблоны и задачи,
чужие — «не найдено» (404). Пары «ресурс → действие» (`template`, `import`, `export`, `job`) нужны ролям, права которых
администратор расширил в БД. Эти ресурсы по умолчанию есть только у организатора и администратора, поэтому обычный пользователь
через них не пройдёт.
"""
import json
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError

from ..core.deps import CurrentUser, guard
from ..core import fslocks
from ..core.errors import invalid_fields, unprocessable, validation_errors
from ..core.etag import apply_etag, check_if_match
from ..core.pagination import PageParams, page_params, respond
from ..db.session import run_tx
from ..schemas.common import Page, errs
from ..schemas import datafields as df
from ..schemas.dataio import (OPTIONS_MESSAGE, ExportColumns, ExportPreview, ExportRequest, ExportStarted, ImportOptions, ImportPreview,
                              ImportStarted, JobOut, TemplateIn, TemplateOut, TemplatePut)
from ..services import exporter, importer, jobs, tabular, templates

router = APIRouter(tags=["Импорт, экспорт, шаблоны и задачи"])

_IF_MATCH_DOC = ("Версия шаблона из заголовка ETag. Если передать и она устарела (шаблон успели изменить), ответ 412 "
                 "и изменение не применяется")


# ---------------------------------------------------------------- 84. Список шаблонов

@router.get("/templates", response_model=Page[TemplateOut], summary="Шаблоны импорта и экспорта (свои и общие; администратору — все)",
            responses=errs(401, 403, 422))
def list_templates(
    template_type: Optional[str] = Query(None, pattern="^(import|export)$", description="import или export"),
    entity_type: Optional[str] = Query(None, description="Источник данных: event, ticket_type, order, audit_log, user"),
    q: Optional[str] = Query(None, max_length=100, description="Поиск по названию"),
    active: Optional[bool] = Query(None, description="Только доступные для выбора (true) или отключённые (false)"),
    owner_id: Optional[int] = Query(None, ge=1, description="Только для администратора: шаблоны одного владельца"),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("O", "template", "read")),
):
    """Организатор видит свои шаблоны и общие (их создаёт администратор), администратор — все. Сортировка: `name` (по умолчанию),
    `template_type`, `entity_type`, `created_at`, `updated_at`."""
    return respond(run_tx(lambda c: templates.list_templates(c, user, params, template_type, entity_type, q, active, owner_id),
                          readonly=True), params)


# ---------------------------------------------------------------- 85. Создание шаблона

@router.post("/templates", response_model=TemplateOut, status_code=201, summary="Создать шаблон: формат, кодировка, разделитель, сопоставление, расписание",
             responses=errs(401, 403, 422))
def create_template(body: TemplateIn, response: Response, user: CurrentUser = Depends(guard("O", "template", "create"))):
    """Шаблон хранит настройки мастера, чтобы не вводить их заново. Расписание (`schedule_cron`, только для экспорта) включает
    выгрузку по времени: планировщик создаёт задачу сам и кладёт файл в список задач. Автоматическая выгрузка берёт источник
    целиком, без фильтров. Ошибки возвращаются списком полей; для сопоставления поле ошибки имеет вид `column_mapping.<колонка>`."""
    item = run_tx(lambda c: templates.create_template(c, user, body), user_id=user.id, ip=user.ip)
    response.headers["ETag"] = item["etag"]
    response.headers["Location"] = "/api/v1/templates/%d" % item["id"]
    return item


# ---------------------------------------------------------------- 86. Шаблон

@router.get("/templates/{template_id}", response_model=TemplateOut, summary="Шаблон", responses=errs(401, 403, 404))
def get_template(template_id: int, request: Request, response: Response, user: CurrentUser = Depends(guard("O", "template", "read"))):
    """Ответ содержит ETag — версию для `If-Match` при изменении и удалении."""
    item = run_tx(lambda c: templates.get_template(c, user, template_id), readonly=True)
    apply_etag(request, response, item["etag"])
    return item


# ---------------------------------------------------------------- 87. Изменение шаблона

@router.put("/templates/{template_id}", response_model=TemplateOut, summary="Изменить шаблон (полная замена настроек, с проверкой версии If-Match)",
            responses=errs(401, 403, 404, 412, 422))
def put_template(template_id: int, body: TemplatePut, request: Request, response: Response,
                 if_match: Optional[str] = Header(None, alias="If-Match", description=_IF_MATCH_DOC),
                 user: CurrentUser = Depends(guard("O", "template", "update"))):
    """PUT заменяет настройки целиком: что не передано, возвращается к значению по умолчанию (разделитель `;`, кодировка `utf-8`,
    формат `csv`, без расписания и сопоставления). Тип шаблона и источник менять нельзя. Общий шаблон может изменять только
    администратор."""
    item = run_tx(lambda c: templates.update_template(c, user, template_id, body, lambda etag: check_if_match(request, etag)),
                  user_id=user.id, ip=user.ip)
    response.headers["ETag"] = item["etag"]
    return item


# ---------------------------------------------------------------- 88. Удаление шаблона

@router.delete("/templates/{template_id}", status_code=204, summary="Удалить шаблон", responses=errs(401, 403, 404, 412))
def delete_template(template_id: int, request: Request,
                    if_match: Optional[str] = Header(None, alias="If-Match", description=_IF_MATCH_DOC),
                    user: CurrentUser = Depends(guard("O", "template", "delete"))):
    """Задачи, запущенные по этому шаблону, остаются в истории (ссылка на шаблон в них обнуляется)."""
    run_tx(lambda c: templates.delete_template(c, user, template_id, lambda etag: check_if_match(request, etag)),
           user_id=user.id, ip=user.ip)
    return Response(status_code=204)


# ---------------------------------------------------------------- параметры импорта из multipart-запроса

_OPTIONS_DOC = ("JSON-объект с параметрами: format, encoding, delimiter, mode (valid_only или all_or_nothing), mapping "
                "({колонка: поле}), defaults ({venue_id, category_id, age_limit}), template_id. Пример: "
                '{"format": "csv", "encoding": "utf-8", "delimiter": ";", "mode": "valid_only", '
                '"mapping": {"Название": "title", "Начало": "start_at", "Площадка": "venue_id"}}')
_FILE_DOC = "Файл CSV, JSON или XLSX, не больше 50 МБ"


def _options_of(raw: str) -> ImportOptions:
    """Поле options — JSON-строка внутри multipart-запроса, поэтому разбирается вручную; ошибки получают путь options.<поле>."""
    try:
        data = json.loads(raw) if raw and raw.strip() else {}
    except ValueError:
        raise unprocessable(OPTIONS_MESSAGE, "options")
    if not isinstance(data, dict):
        raise unprocessable(OPTIONS_MESSAGE, "options")
    try:
        return ImportOptions.model_validate(data)
    except ValidationError as exc:
        raise invalid_fields([{"field": "options" + ("." + e["field"] if e["field"] else ""), "message": e["message"]}
                              for e in validation_errors(exc)])


# ---------------------------------------------------------------- 89. Предпросмотр импорта

@router.post("/import/preview", response_model=ImportPreview, summary="Проверить файл без записи в БД: заголовки, первые строки, автосопоставление, ошибки по строкам",
             responses={**errs(401, 403, 413, 422), 200: {"description": "Результат проверки (JSON) или, при report=true, отчёт об ошибках (CSV)",
                                                         "content": {"text/csv": {}}}})
def import_preview(file: UploadFile = File(..., description=_FILE_DOC), options: str = Form("{}", description=_OPTIONS_DOC),
                   report: bool = Query(False, description="true — вернуть полный отчёт об ошибках файлом CSV (строка, колонка, поле, значение, причина)"),
                   user: CurrentUser = Depends(guard("O", "import", "run"))):
    """Шаги мастера «Файл» и «Сопоставление»: клиент загружает файл, получает заголовки, подобранное сопоставление и первые
    строки, правит сопоставление и вызывает метод повторно, пока не будут сопоставлены обязательные поля (название, начало,
    площадка — их можно заменить значением по умолчанию `defaults.venue_id`). Пока обязательных полей нет, `can_continue = false`,
    а строки не проверяются. Когда всё сопоставлено, проверяются все строки файла по правилам формы мероприятия; в ответе
    первые 200 ошибок (номер строки, колонка, поле, значение, причина), полный список — с параметром `report=true`.
    В БД ничего не записывается."""
    opts = _options_of(options)
    with importer.staged_upload(file.file) as staged:
        body, errors = importer.preview(user, opts, file.filename, staged, full_report=report)
    if report:
        return Response(jobs.report_bytes(errors, body["errors_total"]), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="import-errors.csv"'})
    return body


# ---------------------------------------------------------------- 90. Запуск импорта

@router.post("/import/jobs", response_model=ImportStarted, status_code=202, summary="Запустить импорт мероприятий фоновой задачей",
             responses=errs(401, 403, 409, 413, 422))
def import_start(response: Response, file: UploadFile = File(..., description=_FILE_DOC), options: str = Form("{}", description=_OPTIONS_DOC),
                 user: CurrentUser = Depends(guard("O", "import", "run"))):
    """Файл и параметры проверяются сразу (формат, читаемость, сопоставление, обязательные поля): ошибка возвращается как 422,
    а не как «ошибочная» задача. Затем создаётся задача со статусом `queued`, а работа выполняется в фоне: проверка всех строк,
    потом запись пакетами по 1 000 строк одной транзакцией. Ход выполнения — `GET /jobs/{id}`. Режимы: `valid_only` (по умолчанию) —
    строки без ошибок записываются, остальные попадают в отчёт; `all_or_nothing` — при любой ошибке не записывается ничего и задача
    получает статус `rolled_back`. Созданные мероприятия — черновики. Повторная загрузка того же файла дубликатов не создаёт.
    Одновременно у пользователя не больше трёх незавершённых задач."""
    opts = _options_of(options)
    with importer.staged_upload(file.file) as staged:
        started = importer.start(user, opts, file.filename, staged)
    response.headers["Location"] = "/api/v1/jobs/%d" % started["id"]
    return started


# ---------------------------------------------------------------- 93. История задач

@router.get("/jobs", response_model=Page[JobOut], summary="История задач импорта и экспорта (свои; администратору — все)", responses=errs(401, 403, 422))
def list_jobs(
    job_type: Optional[str] = Query(None, pattern="^(import|export)$", description="import или export"),
    status: Optional[str] = Query(None, pattern="^(queued|running|done|failed|rolled_back)$", description="Статус задачи"),
    entity_type: Optional[str] = Query(None, description="Источник данных: event, ticket_type, order, audit_log, user"),
    template_id: Optional[int] = Query(None, ge=1, description="Задачи, запущенные по шаблону"),
    user_id: Optional[int] = Query(None, ge=1, description="Только для администратора: задачи одного пользователя"),
    params: PageParams = Depends(page_params),
    user: CurrentUser = Depends(guard("O", "job", "read")),
):
    """Сначала новые. Сортировка: `created_at` (по умолчанию), `finished_at`, `status`, `job_type`, `id`."""
    return respond(run_tx(lambda c: jobs.list_jobs(c, user, params, job_type, status, entity_type, template_id, user_id), readonly=True), params)


# ---------------------------------------------------------------- 94. Состояние задачи

@router.get("/jobs/{job_id}", response_model=JobOut, summary="Состояние задачи: статус, прогресс, счётчики, итог", responses=errs(401, 403, 404))
def get_job(job_id: int, user: CurrentUser = Depends(guard("O", "job", "read"))):
    """Клиент опрашивает этот метод, пока `status` не станет `done`, `failed` или `rolled_back`. Чужая задача — 404."""
    return run_tx(lambda c: jobs.get_job(c, user, job_id), readonly=True)


# ---------------------------------------------------------------- 95. Отмена задачи

@router.post("/jobs/{job_id}/cancel", response_model=JobOut, summary="Отменить задачу (откат незавершённой транзакции)",
             responses=errs(401, 403, 404, 409))
def cancel_job(job_id: int, user: CurrentUser = Depends(guard("O", "job", "cancel"))):
    """Задача в очереди отменяется сразу. У выполняющейся ставится отметка `cancel_requested`: фоновая работа замечает её на ближайшем
    шаге, откатывает транзакцию и завершает задачу (импорт — `rolled_back`, выгрузка — `failed`, файла нет). Завершённую задачу
    отменить нельзя (409)."""
    return run_tx(lambda c: jobs.cancel_job(c, user, job_id), user_id=user.id, ip=user.ip)


# ---------------------------------------------------------------- 96. Отчёт об ошибках

@router.get("/jobs/{job_id}/report", summary="Отчёт об ошибках строк (CSV)", responses={**errs(401, 403, 404), 200: {"content": {"text/csv": {}}}})
def job_report(job_id: int, user: CurrentUser = Depends(guard("O", "job", "read"))):
    """CSV в UTF-8 с BOM, разделитель «;»: номер строки, колонка, поле, значение и причина. Если ошибок нет — 404."""
    report, total = run_tx(lambda c: jobs.report_of(c, user, job_id), readonly=True)
    return Response(jobs.report_bytes(report, total), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="import-errors-%d.csv"' % job_id})


# ---------------------------------------------------------------- 91. Столбцы источника экспорта

@router.get("/export/columns", response_model=ExportColumns, summary="Доступные столбцы и связанные сущности для источника экспорта",
            responses=errs(401, 403, 422))
def export_columns(entity_type: str = Query(..., pattern="^(%s)$" % "|".join(df.EXPORT_ENTITIES),
                                            description="Источник: event (мероприятия), ticket_type (продажи по типам билетов), order (заказы), "
                                                        "audit_log (журнал аудита), user (пользователи)"),
                   user: CurrentUser = Depends(guard("O", "export", "run"))):
    """Данные для мастера экспорта: столбцы, сгруппированные по связанным сущностям (мероприятие, площадка, город, билеты и продажи,
    покупатель…), подписи и типы значений, столбцы, отмеченные по умолчанию, фильтры источника, форматы, кодировки и пределы PDF.
    Администраторские столбцы (например, организатор мероприятия) другим ролям не показываются. Журнал аудита и пользователей
    доступны только администратору (403)."""
    exporter.check_source(user, entity_type)
    return exporter.columns_info(entity_type, user.is_admin)


# ---------------------------------------------------------------- 92. Запуск экспорта

@router.post("/export/jobs", status_code=202, summary="Запустить экспорт: источник, фильтры, столбцы, формат, кодировка",
             responses={**errs(401, 403, 404, 409, 422),
                        202: {"description": "Задача поставлена в очередь", "model": ExportStarted},
                        200: {"description": "Только при preview=true: первые строки и число строк, задача не создаётся", "model": ExportPreview}})
def export_start(body: ExportRequest, response: Response, user: CurrentUser = Depends(guard("O", "export", "run"))):
    """Выгрузка выполняется фоновой задачей (ЭКС-05): ответ 202 с номером задачи приходит сразу, ход выполнения показывает
    `GET /jobs/{id}`, готовый файл отдаёт `GET /jobs/{id}/file`. Запрос проверяется целиком до постановки в очередь: права на
    источник (403), мероприятие из фильтра (404), столбцы, фильтры, формат и пределы PDF (422 со списком полей).

    * Источники: `event` — мероприятия; `ticket_type` — продажи по типам билетов (обязателен фильтр `event_id`); `order` — заказы
      с составом, кодами билетов и мероприятием; `audit_log` и `user` — только администратору.
    * Фильтры берутся с экрана, из которого открыт мастер (ЭКС-02); `ids` — выделенные строки таблицы.
    * Столбцы — ключи из `GET /export/columns` в нужном порядке; связанные сущности (площадка, город, покупатель) добавляются
      выбором их столбцов (ЭКС-04). Без `columns` берутся столбцы шаблона, а без шаблона — отмеченные по умолчанию.
    * Организатор выгружает только своё; контакты покупателей у него в маске (имя «Иван Петров» → «Иван П.», почта → `i***@example.com`).
    * Данные читаются из единого снимка БД: файл согласован, даже если во время выгрузки менялись заказы. Время мероприятий —
      местное по городу площадки.
    * `preview=true` ничего не запускает и возвращает первые три строки в виде текста и общее число строк (ЭКС-03).
    * Одновременно у пользователя не больше трёх незавершённых задач (409)."""
    if body.preview:
        return JSONResponse(exporter.preview(user, body), status_code=200)
    started = exporter.start(user, body)
    response.headers["Location"] = "/api/v1/jobs/%d" % started["id"]
    return started


# ---------------------------------------------------------------- 97. Файл результата экспорта

_FILE_TYPES = {media: {} for media in tabular.CONTENT_TYPES.values()}


class _LockedFileResponse(FileResponse):
    def __init__(self, *args, file_lock, **kwargs):
        super().__init__(*args, **kwargs)
        self._file_lock = file_lock

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._file_lock.release()


@router.get("/jobs/{job_id}/file", summary="Скачать файл результата экспорта",
            responses={**errs(401, 403, 404, 409), 200: {"description": "Файл выгрузки", "content": _FILE_TYPES}})
def job_file(job_id: int, user: CurrentUser = Depends(guard("O", "job", "read"))):
    """Файл отдаётся владельцу задачи (администратору — любой) после того, как задача получила статус `done`. Имя файла — в
    заголовке `Content-Disposition` (кириллица по RFC 5987); CSV и JSON — в кодировке, указанной при запуске. Чужая задача — 404;
    выполняющаяся — 409; ошибочная или отменённая — 404 (файла нет); при истёкшем сроке хранения (7 суток) — 404 с кодом `file_expired`."""
    # Сначала проверяем права/статус без ожидания выполняющейся задачи.
    run_tx(lambda c: exporter.download(c, user, job_id), readonly=True)
    file_lock = fslocks.job_lock(job_id)
    file_lock.acquire()
    try:
        path, row = run_tx(lambda c: exporter.download(c, user, job_id), readonly=True)
        media_type = tabular.content_type(row["file_format"], (row["options"] or {}).get("encoding", "utf-8"))
        name = row["file_name"] or "export.%s" % row["file_format"]
        return _LockedFileResponse(path, file_lock=file_lock, media_type=media_type,
                                   headers={"Content-Disposition": exporter.content_disposition(name), "Cache-Control": "no-store"})
    except BaseException:
        file_lock.release()
        raise
