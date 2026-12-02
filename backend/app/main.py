import uvicorn

from app.bootstrap.application import create_app
from app.config import Settings


def main() -> None:
    """从统一配置启动服务，访问日志由请求中间件记录。"""
    settings = Settings()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, access_log=False)


if __name__ == "__main__":
    main()
