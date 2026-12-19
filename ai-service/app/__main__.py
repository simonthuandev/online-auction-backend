import uvicorn

from app.config import get_settings


def main() -> None:
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=settings.ai_port,
        log_level=settings.ai_log_level.lower(),
    )


if __name__ == "__main__":
    main()
