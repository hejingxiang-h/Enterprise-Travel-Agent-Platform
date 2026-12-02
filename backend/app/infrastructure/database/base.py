from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

from app.infrastructure.database.naming import NAMING_CONVENTION


class Base(DeclarativeBase):
    """ORM 模型及 Alembic 共用的声明式基类。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
