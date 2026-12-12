"""Guard production dependencies and migration ownership."""

import ast
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_no_legacy_dependencies():
    retired = {"langgraph", "psycopg", "psycopg2", "mcp_recruiting", "faker"}
    config = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    for dependency in config["project"]["dependencies"]:
        name = re.split(r"[\[<>=!~ ]", dependency)[0].lower().replace("-", "_")
        assert name not in retired, dependency
    for folder in (ROOT / "backend", ROOT / "scripts"):
        for path in folder.rglob("*.py"):
            tree = ast.parse(path.read_text("utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                else:
                    continue
                assert not retired.intersection(name.split(".")[0] for name in names), path


def test_no_migration_triggers():
    for path in (ROOT / "backend" / "migrations").glob("*.sql"):
        sql = re.sub(r"/\*.*?\*/|--[^\n]*", "", path.read_text("utf-8"), flags=re.S)
        assert not re.search(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:CONSTRAINT\s+)?TRIGGER\b",
                             sql, re.I), path


def test_no_retired_demo_entrypoints():
    assert not (ROOT / "start-demo.cmd").exists()
    paths = [ROOT / "README.md", ROOT / "start.cmd"]
    paths.extend((ROOT / "frontend" / "src").rglob("*"))
    for path in paths:
        if path.is_file():
            content = path.read_text("utf-8")
            assert "start-demo.cmd" not in content, path
            assert "DemoBar" not in content, path


def test_match_blocked_company_boundaries():
    from app.core.scorer import match_blocked_company

    assert match_blocked_company("Acme labs", (("Acme",), ())) == "Acme"
    assert match_blocked_company("MYACMELABS", (("Acme",), ())) == ""
    assert match_blocked_company("北京ＡＣＭＥ技术", (("Acme",), ())) == "Acme"
    assert match_blocked_company("cloud-ibm consulting", ((), ("IBM",))) == "IBM"
    assert match_blocked_company("cloudIBM", ((), ("IBM",))) == ""
    assert match_blocked_company("IBM2", ((), ("IBM",))) == "IBM"
    assert match_blocked_company("ＡＣＭＥ", (("=Acme",), ())) == "Acme"
    assert match_blocked_company("Acme labs", (("=Acme",), ())) == ""
    assert match_blocked_company("上海万宝盛华科技", (("万宝盛华",), ())) == "万宝盛华"
    assert match_blocked_company("华中智能科技", ((), ("中智",))) == ""
