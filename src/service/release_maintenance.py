"""Operator-only recovery mode: preserve new state while keeping history readable."""

import os

from starlette.responses import JSONResponse


def read_only_release():
    value = os.environ.get("SCAT_RELEASE_READ_ONLY", "0")
    if value not in {"0", "1"}:
        raise ValueError("invalid_release_read_only_flag")
    return value == "1"


class ReleaseMaintenanceMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] == "http"
            and read_only_release()
            and (
                scope["method"] not in {"GET", "HEAD", "OPTIONS"}
                or scope.get("path", "").endswith("/memory/context")
            )
        ):
            await JSONResponse(
                {
                    "detail": "服务维护中，历史记录仍可查看，暂不接受新请求。",
                    "error_code": "release_read_only",
                },
                status_code=503,
                headers={"Retry-After": "60"},
            )(scope, receive, send)
            return
        await self.app(scope, receive, send)
