"""Ручной запуск существующего служебного прохода (АДМ-10)."""
from fastapi import APIRouter, Depends

from ..core.deps import CurrentUser, check_admin_network, guard
from ..core.errors import conflict
from ..db.session import run_tx
from ..schemas.common import errs
from ..services import audit, maintenance

router = APIRouter(prefix="/admin", tags=["Администрирование: обслуживание"], dependencies=[Depends(check_admin_network)])


@router.post("/maintenance/run", summary="Запустить служебный проход вручную", responses=errs(401, 403, 409))
def run_maintenance(user: CurrentUser = Depends(guard("A"))):
    """Выполняет те же шаги, что планировщик. При параллельном проходе возвращает 409.

    Шаги выполняются раздельными транзакциями, поэтому ошибка одного шага не откатывает остальные.
    Подробности ошибок не возвращаются в ответе, поскольку могут содержать секреты.
    """
    try:
        result = maintenance.run_guarded()
    except maintenance.MaintenanceBusy:
        raise conflict("Служебный проход уже выполняется") from None
    safe = {**result, "steps": {name: ({**item, "error": "Ошибка шага; подробности в журнале"} if not item["ok"] else item)
                                for name, item in result["steps"].items()}}
    run_tx(lambda c: audit.write(c, user.id, "update", "maintenance", None,
                                "warning" if result["failed"] else "info", new={"processed": result["processed"],
                                "failed": result["failed"]}, ip=user.ip), user_id=user.id, ip=user.ip)
    return safe
