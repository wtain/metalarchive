"""sync.yml: the named environments this machine can sync between.

    default_into: dev            # optional: used when --into is omitted
    environments:
      dev:
        url: ${SYNC_DATABASE_URL}
        media_path: ./media      # where this environment's media files live (writable from here)
      prod:
        url: postgresql://metrics:${PROD_DB_PASSWORD}@localhost:5433/telegram_metrics   # via SSH tunnel
        media_url: https://example.com/media                                            # or media_path
        media_user: ${PROD_MEDIA_USER}          # optional: basic auth in front of media_url
        media_password: ${PROD_MEDIA_PASSWORD}  # (both or neither; https only)

`${VAR}` is replaced from the process environment so no password has to be written into the file.
"""
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import yaml

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Environment:
    name: str
    url: str
    media_url: Optional[str] = None
    media_path: Optional[Path] = None
    media_user: Optional[str] = None
    media_password: Optional[str] = None


@dataclass(frozen=True)
class SyncConfig:
    environments: dict
    default_into: Optional[str] = None

    def get(self, name: str) -> Environment:
        try:
            return self.environments[name]
        except KeyError:
            known = ", ".join(sorted(self.environments)) or "none"
            raise ConfigError(f"unknown environment {name!r} (configured: {known})") from None


def _interpolate(value: str, where: str) -> str:
    def replace(match):
        var = match.group(1)
        if var not in os.environ:
            raise ConfigError(f"{where}: environment variable {var} is not set")
        return os.environ[var]

    return _VAR.sub(replace, value)


def _media_credentials(entry: dict, where: str):
    user, password = entry.get("media_user"), entry.get("media_password")
    if user is None and password is None:
        return None, None
    if not user or not password:
        raise ConfigError(f"{where}: media_user and media_password must be set together")
    user, password = _interpolate(str(user), where), _interpolate(str(password), where)
    if not user or not password:
        raise ConfigError(f"{where}: media_user / media_password resolved to an empty value")
    if ":" in user:
        raise ConfigError(f"{where}: media_user must not contain ':'")
    return user, password


def _check_credentials_transport(media_url: Optional[str], where: str) -> None:
    """Basic auth is plaintext: only send it over https (or to this machine)."""
    if not media_url:
        raise ConfigError(f"{where}: media_user needs media_url")
    parsed = urlparse(media_url)
    if parsed.scheme != "https" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ConfigError(f"{where}: media credentials are only sent over https (media_url is {media_url})")


def load_config(path) -> SyncConfig:
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"config file not found: {path} (copy sync.example.yml to sync.yml)")
    raw = yaml.safe_load(path.read_text()) or {}
    envs_raw = raw.get("environments")
    if not isinstance(envs_raw, dict) or not envs_raw:
        raise ConfigError(f"{path}: 'environments' must be a non-empty mapping")

    environments = {}
    for name, entry in envs_raw.items():
        where = f"{path}: environments.{name}"
        if not isinstance(entry, dict) or not entry.get("url"):
            raise ConfigError(f"{where}: 'url' is required")
        media_path = entry.get("media_path")
        media_user, media_password = _media_credentials(entry, where)
        media_url = _interpolate(str(entry["media_url"]), where).rstrip("/") if entry.get("media_url") else None
        if media_user is not None:
            _check_credentials_transport(media_url, where)
        environments[name] = Environment(
            name=name,
            url=_interpolate(str(entry["url"]), where),
            media_url=media_url,
            media_path=Path(_interpolate(str(media_path), where)).expanduser() if media_path else None,
            media_user=media_user,
            media_password=media_password,
        )

    default_into = raw.get("default_into")
    if default_into is not None and default_into not in environments:
        raise ConfigError(f"{path}: default_into {default_into!r} is not a configured environment")
    return SyncConfig(environments=environments, default_into=default_into)
