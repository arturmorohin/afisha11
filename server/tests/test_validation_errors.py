"""Имя поля в ошибке проверки (422): откуда пришло значение (тело, строка запроса), клиенту не нужно, а имя самого поля — нужно,
даже если оно совпадает с таким словом (`path`, `body`, `query`)."""
import pytest
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError, field_validator

from app.core.errors import validation_errors


def request_error(*loc):
    return RequestValidationError([{"type": "value_error", "loc": loc, "msg": "Value error, плохо", "input": None}])


def test_request_source_is_dropped_but_the_field_name_stays():
    assert validation_errors(request_error("body", "title")) == [{"field": "title", "message": "плохо"}]
    assert validation_errors(request_error("query", "page")) == [{"field": "page", "message": "плохо"}]
    assert validation_errors(request_error("body", "path")) == [{"field": "path", "message": "плохо"}]              # поле назвали как источник
    assert validation_errors(request_error("body", "query", "body")) == [{"field": "query.body", "message": "плохо"}]
    assert validation_errors(request_error("body", "items", 2, "name")) == [{"field": "items.2.name", "message": "плохо"}]
    assert validation_errors(request_error("body"))[0]["field"] is None                                          # ошибка всего тела


class Sample(BaseModel):
    body: str
    path: str = "x"

    @field_validator("path")
    @classmethod
    def _path(cls, value):
        raise ValueError("нельзя")


def test_model_errors_keep_every_word_of_the_path():
    with pytest.raises(ValidationError) as exc:
        Sample.model_validate({"body": 5})
    assert {e["field"] for e in validation_errors(exc.value)} == {"body"}        # у модели нет «источника запроса»: body — это поле
    with pytest.raises(ValidationError) as exc:
        Sample.model_validate({"body": "ok", "path": "p"})
    assert validation_errors(exc.value) == [{"field": "path", "message": "нельзя"}]
