from sqlalchemy import Engine, create_engine

from app.core.config import Settings


def create_database_engine(settings: Settings) -> Engine | None:
    if not settings.database_url:
        return None
    options = {
        "pool_pre_ping": True,
        "pool_recycle": 300,
        "pool_timeout": 3,
    }
    if settings.database_url.startswith("postgresql+"):
        options["connect_args"] = {"connect_timeout": 3}
    return create_engine(
        settings.database_url,
        **options,
    )
