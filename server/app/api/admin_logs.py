"""Журнал приложения: ограниченный просмотр, очищенная выгрузка и уровень."""
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, field_validator

from ..core import applog
from ..core.context import get_settings
from ..core.deps import CurrentUser, check_admin_network, guard
from ..core.errors import not_found, unprocessable
from ..db.session import run_tx
from ..schemas.common import errs
from ..services import audit
from ..services.catalog import parse_moment, zone

router = APIRouter(prefix='/admin/logs', tags=['Администрирование: журналы'], dependencies=[Depends(check_admin_network)])
_level_lock = threading.Lock()


class LogPage(BaseModel):
    items: List[Dict[str, Any]]
    page: int
    page_size: int
    total: int
    pages: int
    truncated: bool
    oversized_skipped: int


class LevelInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    level: str

    @field_validator('level')
    @classmethod
    def check_level(cls, value):
        value = value.upper()
        if value not in applog.LEVELS:
            raise ValueError('Допустимые уровни: ' + ', '.join(applog.LEVELS))
        return value


class LevelOutput(BaseModel):
    level: str
    scope: str = 'process'


@router.get('', response_model=LogPage, summary='Просмотреть журнал приложения', responses=errs(401, 403, 422))
def logs(response: Response, level: Optional[str] = Query(None), q: Optional[str] = Query(None, min_length=1, max_length=200),
         date_from: Optional[str] = Query(None), date_to: Optional[str] = Query(None),
         page: int = Query(1, ge=1, le=2000), page_size: int = Query(50, ge=1, le=100),
         user: CurrentUser = Depends(guard('A'))):
    """Новейшие записи первыми. Уровень — минимальный. Результат может быть ограничен: `truncated=true`.

    Поиск выполняется только по очищенным данным. Сканируется не более 16 МиБ и 200 тысяч строк; строки длиннее 64 КиБ пропускаются.
    Периоды без часового пояса трактуются в Москве, границы включительны.
    """
    if level is not None:
        level = level.upper()
        if level not in applog.LEVELS:
            raise unprocessable('Недопустимый уровень журнала', 'level')
    start = parse_moment(date_from, 'date_from', zone(None))
    end = parse_moment(date_to, 'date_to', zone(None), end_of_day=True)
    if start and end and start > end:
        raise unprocessable('Начало периода позже окончания', 'date_from')
    response.headers['Cache-Control'] = 'no-store'
    return applog.read_log(get_settings().log_dir, level=level, q=q, since=start, until=end, page=page, page_size=page_size)


def _stream(file):
    try:
        while chunk := file.read(64 * 1024):
            yield chunk
    finally:
        file.close()


@router.get('/download', summary='Скачать очищенные журналы ZIP', responses=errs(401, 403, 404))
def download(user: CurrentUser = Depends(guard('A'))):
    """Только afisha.log и его ротации .1–.10; записи очищены, в каждом файле новые идут первыми.

    ZIP ограничен 16 МиБ исходных и 16 МиБ очищенных данных; `manifest.json` сообщает об усечении и пропущенных длинных строках.
    """
    file = applog.zip_logs(get_settings().log_dir)
    if file is None:
        raise not_found('Журнал')
    try:
        run_tx(lambda c: audit.write(c, user.id, 'export', 'app_log', None, 'info',
                                     new={'format': 'zip'}, ip=user.ip), user_id=user.id, ip=user.ip)
    except BaseException:
        file.close()
        raise
    return StreamingResponse(_stream(file), media_type='application/zip',
                             headers={'Content-Disposition': 'attachment; filename="afisha-logs.zip"', 'Cache-Control': 'no-store'})


@router.put('/level', response_model=LevelOutput, summary='Изменить уровень журнала в текущем процессе', responses=errs(401, 403, 422))
def set_level(body: LevelInput, user: CurrentUser = Depends(guard('A'))):
    """Изменение действует без перезапуска только в данном процессе; после перезапуска берётся AFISHA_LOG_LEVEL."""
    with _level_lock:
        old = applog.current_level()
        if old != body.level:
            run_tx(lambda c: audit.write(c, user.id, 'update', 'app_log_level', None, 'security',
                                         {'level': old}, {'level': body.level}, user.ip), user_id=user.id, ip=user.ip)
            applog.set_level(body.level)
    return {'level': applog.current_level(), 'scope': 'process'}
