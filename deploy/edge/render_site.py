#!/usr/bin/env python3
"""Render deploy/edge/metalarchive.caddy.tmpl from an env file (default .env.prod).

    python3 deploy/edge/render_site.py [.env.prod] > metalarchive.caddy

Reads DOMAIN, BASIC_AUTH_USER and BASIC_AUTH_HASH. The env file is parsed here, not
sourced by a shell, because the bcrypt hash contains `$`. Values may be wrapped in
single or double quotes. Stdlib only.
"""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")
USER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
HASH_RE = re.compile(r"^\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}$")  # bcrypt, 60 chars


def parse_env(text):
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]
        out[key.strip()] = val
    return out


def render(env, template):
    domain = env.get("DOMAIN", "")
    user = env.get("BASIC_AUTH_USER", "")
    pw = env.get("BASIC_AUTH_HASH", "")
    if not HOST_RE.match(domain):
        raise SystemExit(f"DOMAIN={domain!r} is not a fully qualified lower-case hostname")
    if not USER_RE.match(user):
        raise SystemExit("BASIC_AUTH_USER is missing or has characters outside A-Za-z0-9._-")
    if not HASH_RE.match(pw):
        raise SystemExit(
            "BASIC_AUTH_HASH is not a bcrypt hash (60 chars, starts $2a$14$...). "
            "Single-quote it in .env.prod; make one with `caddy hash-password`."
        )
    return (
        template.replace("__DOMAIN__", domain)
        .replace("__BASIC_AUTH_USER__", user)
        .replace("__BASIC_AUTH_HASH__", pw)
    )


def main(argv):
    env_path = Path(argv[1]) if len(argv) > 1 else Path(".env.prod")
    env = parse_env(env_path.read_text())
    sys.stdout.write(render(env, (HERE / "metalarchive.caddy.tmpl").read_text()))


if __name__ == "__main__":
    main(sys.argv)
