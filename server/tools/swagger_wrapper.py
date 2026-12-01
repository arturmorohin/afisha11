"""Только для расходного стенда: обычный FastAPI, локальные ресурсы Swagger UI.

API и его OpenAPI остаются приложением; подменяется только HTML документации,
чтобы браузеру не требовался доступ к CDN. На рабочем сервере не используется.
"""
from pathlib import Path

from fastapi.openapi.docs import get_swagger_ui_html
from starlette.responses import FileResponse

from app.main import create_app

ASSETS = Path(__file__).resolve().parent / 'swagger_assets'


def create_stand_app():
    app = create_app()

    async def stand(scope, receive, send):
        if scope['type'] == 'http' and scope['method'] == 'GET':
            path = scope['path']
            if path == '/api/v1/docs':
                response = get_swagger_ui_html(
                    openapi_url='/api/v1/openapi.json', title='Афиша 11 — Swagger стенд',
                    swagger_js_url='/__stand/swagger-ui-bundle.js',
                    swagger_css_url='/__stand/swagger-ui.css',
                    swagger_favicon_url='data:,',
                )
                return await response(scope, receive, send)
            files = {'/__stand/swagger-ui-bundle.js': 'swagger-ui-bundle.js',
                     '/__stand/swagger-ui.css': 'swagger-ui.css'}
            if path in files:
                return await FileResponse(ASSETS / files[path])(scope, receive, send)
        return await app(scope, receive, send)

    return stand
