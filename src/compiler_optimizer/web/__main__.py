"""Run with python -m compiler_optimizer.web after installing .[web].

On ECS the coordinator's CA certificate and the operator's capability record arrive as
injected values (``WEB_OPTIMIZER_CA_PEM`` and ``WEB_CAPABILITY_JSON``), while the adapter
reads files. ``prepare_environment`` writes them to private files first and removes the
values from the environment. A capability value that is not a JSON object (the AWS
placeholder ``pending``) selects no record, so submissions stay disabled.
"""

import json
import os
from pathlib import Path

from compiler_optimizer.runtime.tls_material import materialize

MAX_CAPABILITY_BYTES = 64 * 1024


def prepare_environment(environ):
    """Return a copy of ``environ`` with injected PEM and capability values as file paths."""
    env = materialize(environ)
    record = env.pop("WEB_CAPABILITY_JSON", None)
    if record is None:
        return env
    if env.get("WEB_CAPABILITY_FILE"):
        raise ValueError("set WEB_CAPABILITY_JSON or WEB_CAPABILITY_FILE, not both")
    if len(record.encode()) > MAX_CAPABILITY_BYTES:
        raise ValueError("WEB_CAPABILITY_JSON is too large")
    try:
        parsed = json.loads(record)
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        return env
    directory = Path(env.get("WEB_RUNTIME_DIRECTORY", "/tmp/compiler-web"))
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("WEB_RUNTIME_DIRECTORY must be a real directory")
    path = directory / "capability.json"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as output:
        json.dump(parsed, output)
    env["WEB_CAPABILITY_FILE"] = str(path)
    return env


def main():
    import uvicorn

    prepared = prepare_environment(dict(os.environ))
    os.environ.clear()
    os.environ.update(prepared)

    from compiler_optimizer.web.app import create_app

    uvicorn.run(
        create_app(),
        host=os.getenv("WEB_HOST", "127.0.0.1"),
        port=int(os.getenv("WEB_PORT", "8080")),
        # Behind a TLS-terminating load balancer the browser's origin is https://; trust
        # X-Forwarded-Proto only from FORWARDED_ALLOW_IPS (default: loopback only).
        proxy_headers=True,
        forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"),
        server_header=False,
    )


if __name__ == "__main__":
    main()
