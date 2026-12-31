from __future__ import annotations

import uvicorn

from app.main import app
from app.settings import get_settings


def main() -> None:
    settings = get_settings()
    uvicorn.run(app, host=settings.app_host, port=settings.app_port)


if __name__ == "__main__":
    main()
