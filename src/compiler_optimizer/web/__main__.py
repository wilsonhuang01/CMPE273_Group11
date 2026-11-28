"""Run with python -m compiler_optimizer.web after installing .[web]."""

import os

import uvicorn

from compiler_optimizer.web.app import create_app

if __name__ == "__main__":
    uvicorn.run(
        create_app(),
        host=os.getenv("WEB_HOST", "127.0.0.1"),
        port=int(os.getenv("WEB_PORT", "8080")),
    )
