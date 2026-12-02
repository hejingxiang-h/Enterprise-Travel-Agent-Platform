from dataclasses import dataclass

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

__all__ = ["VECTOR", "VectorExtensionStatus", "inspect_vector_extension"]


@dataclass(frozen=True, slots=True)
class VectorExtensionStatus:
    """服务端 pgvector 可安装版本，以及此数据库中已安装的版本。"""

    available_version: str | None
    installed_version: str | None


async def inspect_vector_extension(connection: AsyncConnection) -> VectorExtensionStatus:
    """查询当前数据库的扩展目录，不安装扩展或修改会话。"""
    result = await connection.execute(
        text(
            "SELECT default_version, installed_version "
            "FROM pg_catalog.pg_available_extensions WHERE name = 'vector'"
        )
    )
    row = result.one_or_none()
    if row is None:
        return VectorExtensionStatus(None, None)
    return VectorExtensionStatus(row.default_version, row.installed_version)
