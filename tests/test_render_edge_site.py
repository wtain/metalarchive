import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "render_site", Path(__file__).resolve().parent.parent / "deploy/edge/render_site.py"
)
rs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rs)

HASH = "$2a$14$" + "a" * 53
TMPL = (rs.HERE / "metalarchive.caddy.tmpl").read_text()


def env(**kw):
    base = {"DOMAIN": "stats.example.fyi", "BASIC_AUTH_USER": "ramiz", "BASIC_AUTH_HASH": HASH}
    base.update(kw)
    return base


def test_parse_env_keeps_dollar_hash_in_single_quotes():
    parsed = rs.parse_env(f"DOMAIN=x.fyi\n# c\nBASIC_AUTH_HASH='{HASH}'\n")
    assert parsed["BASIC_AUTH_HASH"] == HASH


def test_render_fills_every_placeholder():
    out = rs.render(env(), TMPL)
    assert "__" not in out
    assert "stats.example.fyi {" in out and f"ramiz {HASH}" in out


@pytest.mark.parametrize("bad", [
    {"DOMAIN": ""}, {"DOMAIN": "localhost"}, {"DOMAIN": "a.fyi {\n respond 200"},
    {"BASIC_AUTH_USER": ""}, {"BASIC_AUTH_USER": "a b"},
    {"BASIC_AUTH_HASH": "$2a$14"},  # what unquoted compose interpolation leaves
    {"BASIC_AUTH_HASH": "plaintext"},
])
def test_render_refuses_bad_values(bad):
    with pytest.raises(SystemExit):
        rs.render(env(**bad), TMPL)
