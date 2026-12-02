from pydantic import BaseModel


class ApiResponse[T](BaseModel):
    """API 的统一响应信封，data 类型由各接口声明。"""

    code: int
    message: str
    data: T
    request_id: str
