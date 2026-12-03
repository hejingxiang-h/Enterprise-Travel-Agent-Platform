"""将受信主体的 HTTP 请求转交任务内核。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.core.errors import BusinessError
from app.core.responses import ApiResponse
from app.harness.contracts import (
    CommandReceipt,
    CreateTask,
    TaskCommand,
    TaskPage,
    TaskPrincipal,
    TaskView,
)
from app.harness.state_machine import TaskAction, TaskState
from app.harness.task_manager import TaskManager
from app.infrastructure.database.dependencies import DatabaseSession

router = APIRouter(prefix="/tasks", tags=["tasks"])


def get_task_principal(request: Request) -> TaskPrincipal:
    """仅接收认证适配器放入服务端请求状态的主体。未安装适配器时拒绝。"""
    principal = getattr(request.state, "task_principal", None)
    if not isinstance(principal, TaskPrincipal):
        raise BusinessError(40101, "Task authentication required", status_code=401)
    return principal


def get_manager(
    principal: Annotated[TaskPrincipal, Depends(get_task_principal)], session: DatabaseSession
) -> TaskManager:
    """组装用例，路由层不直接读写任务数据。"""
    return TaskManager(session, principal)


Manager = Annotated[TaskManager, Depends(get_manager)]


@router.post("", status_code=201)
async def create_task(
    body: CreateTask, request: Request, manager: Manager
) -> ApiResponse[CommandReceipt]:
    """创建待执行任务。"""
    return ApiResponse(
        code=0,
        message="success",
        data=await manager.create(body),
        request_id=request.state.request_id,
    )


@router.get("")
async def list_tasks(
    request: Request,
    manager: Manager,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: UUID | None = None,
    status: TaskState | None = None,
) -> ApiResponse[TaskPage]:
    """按状态过滤并分页查询主体自有任务。"""
    return ApiResponse(
        code=0,
        message="success",
        data=await manager.list_tasks(limit, cursor, status),
        request_id=request.state.request_id,
    )


@router.get("/{task_id}")
async def get_task(task_id: UUID, request: Request, manager: Manager) -> ApiResponse[TaskView]:
    """查询任务快照。"""
    return ApiResponse(
        code=0,
        message="success",
        data=await manager.get(task_id),
        request_id=request.state.request_id,
    )


@router.post("/{task_id}/pause")
async def pause_task(
    task_id: UUID, body: TaskCommand, request: Request, manager: Manager
) -> ApiResponse[CommandReceipt]:
    """登记暂停意图，由后续 Worker 在安全点完成暂停。"""
    data = await manager.execute(task_id, TaskAction.PAUSE, body)
    return ApiResponse(code=0, message="success", data=data, request_id=request.state.request_id)


@router.post("/{task_id}/resume")
async def resume_task(
    task_id: UUID, body: TaskCommand, request: Request, manager: Manager
) -> ApiResponse[CommandReceipt]:
    """登记恢复意图，当前阶段不派发。"""
    data = await manager.execute(task_id, TaskAction.RESUME, body)
    return ApiResponse(code=0, message="success", data=data, request_id=request.state.request_id)


@router.post("/{task_id}/cancel")
async def cancel_task(
    task_id: UUID, body: TaskCommand, request: Request, manager: Manager
) -> ApiResponse[CommandReceipt]:
    """取消尚未执行的任务，或登记需安全结束的在途任务。"""
    data = await manager.execute(task_id, TaskAction.CANCEL, body)
    return ApiResponse(code=0, message="success", data=data, request_id=request.state.request_id)
