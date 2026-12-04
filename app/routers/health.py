from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

router = APIRouter()


@router.get("/livez", include_in_schema=False)
@router.get("/health", include_in_schema=False)
def livez():
    return {"status": "ok"}


@router.get("/readyz", include_in_schema=False)
def readyz(request: Request):
    engine = request.app.state.db_engine
    if engine is None:
        return JSONResponse({"status": "degraded"}, status_code=503)
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:
        request.app.state.logger.warning(
            "database_readiness_failed",
            extra={"event": "database_readiness_failed", "error_type": type(exc).__name__},
        )
        return JSONResponse({"status": "degraded"}, status_code=503)
    return {"status": "ok"}
