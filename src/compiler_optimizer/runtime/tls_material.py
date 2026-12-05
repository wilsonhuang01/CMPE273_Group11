"""TLS material passed as PEM text in the environment (action T).

ECS injects secrets as environment variables, while the services read certificates from
files. Before settings are parsed, ``materialize`` writes any ``*_PEM`` variable to a
private directory (``TLS_MATERIAL_DIRECTORY``, on the task's tmpfs) and replaces it with
the matching path variable:

- ``RPC_TLS_CERT_PEM`` / ``RPC_TLS_KEY_PEM`` -> ``RPC_TLS_CERT`` / ``RPC_TLS_KEY``
- ``COORDINATOR_CA_PEM`` -> ``COORDINATOR_CA``
- ``WEB_OPTIMIZER_CA_PEM`` -> ``WEB_OPTIMIZER_CA`` (the web adapter trusting the coordinator)
- ``AGENT_CA_PEM`` -> ``AGENT_CA_DIRECTORY``. The agent client trusts ``<role>.crt``
  per agent, so the internal CA is written once for each role.

The PEM values are removed from the returned environment, so they do not reach child
processes or appear in a settings repr.
"""

import os
from pathlib import Path

PEM_PATHS = {
    "RPC_TLS_CERT_PEM": ("RPC_TLS_CERT", "server.crt", 0o644),
    "RPC_TLS_KEY_PEM": ("RPC_TLS_KEY", "server.key", 0o600),
    "COORDINATOR_CA_PEM": ("COORDINATOR_CA", "coordinator-ca.crt", 0o644),
    "WEB_OPTIMIZER_CA_PEM": ("WEB_OPTIMIZER_CA", "web-optimizer-ca.crt", 0o644),
}
MAX_PEM_BYTES = 64 * 1024


def _check(name, value):
    if len(value.encode()) > MAX_PEM_BYTES or "-----BEGIN " not in value:
        raise ValueError(f"{name} is not PEM text")
    if name.endswith("KEY_PEM") and "PRIVATE KEY-----" not in value:
        raise ValueError(f"{name} is not a PEM private key")
    if not name.endswith("KEY_PEM") and "CERTIFICATE-----" not in value:
        raise ValueError(f"{name} is not a PEM certificate")


def _write(path, value, mode):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    with os.fdopen(descriptor, "w") as output:
        output.write(value if value.endswith("\n") else value + "\n")
    os.chmod(path, mode)


def materialize(environ):
    """Return a copy of ``environ`` with PEM values replaced by private file paths."""
    names = [name for name in (*PEM_PATHS, "AGENT_CA_PEM") if environ.get(name)]
    if not names:
        return dict(environ)
    env = dict(environ)
    directory = Path(env.get("TLS_MATERIAL_DIRECTORY", "/tmp/optimizer-tls"))
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("TLS_MATERIAL_DIRECTORY must be a real directory")
    os.chmod(directory, 0o700)
    for name in names:
        value = env.pop(name)
        _check(name, value)
        if name == "AGENT_CA_PEM":
            from compiler_optimizer.shared.agents_rpc import AGENT_NAMES

            agents = directory / "agent-ca"
            agents.mkdir(exist_ok=True, mode=0o700)
            for role in AGENT_NAMES:
                _write(agents / f"{role}.crt", value, 0o644)
            target, path = "AGENT_CA_DIRECTORY", agents
        else:
            target, file_name, mode = PEM_PATHS[name]
            path = directory / file_name
            _write(path, value, mode)
        if env.get(target):
            raise ValueError(f"set {name} or {target}, not both")
        env[target] = str(path)
    return env
