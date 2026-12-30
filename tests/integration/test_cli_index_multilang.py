"""End-to-end integration test against monorepo_multilang fixture (M3)."""

import json
import shutil
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from prograph.cli import app

runner = CliRunner()

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "monorepo_multilang"


@pytest.fixture
def fresh_multilang_fixture(tmp_path: Path) -> Path:
    dst = tmp_path / "monorepo_multilang"
    shutil.copytree(FIXTURE, dst)
    return dst


def _run(args: list[str]) -> dict:
    result = runner.invoke(app, [*args, "--json"])
    assert result.exit_code == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def _edges(monorepo: Path) -> list[tuple[str, str, str | None]]:
    """Return (consumer_name, publisher_name, dep_name) for every package_dep edge."""
    db = monorepo / ".prograph" / "graph.db"
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(
            """
            SELECT consumer.name, publisher.name, json_extract(e.attrs_json, '$.dep_name')
            FROM edges e
            JOIN projects consumer ON consumer.id = e.from_id
            JOIN projects publisher ON publisher.id = e.to_id
            WHERE e.kind = 'package_dep'
            ORDER BY consumer.name, publisher.name
            """
        ).fetchall()
    finally:
        conn.close()
    return rows


def test_multilang_index_detects_all_cross_lang_edges(fresh_multilang_fixture: Path):
    runner.invoke(app, ["init", "--monorepo", str(fresh_multilang_fixture)])
    summary = _run(["index", "--monorepo", str(fresh_multilang_fixture)])

    # 8 projects: 4 py + 2 rust + 2 js
    assert summary["n_projects"] == 8, summary
    # 5 cross-project edges:
    #   1. py_consumer  -> py_publisher  (via [project].dependencies)
    #   2. py_consumer  -> py_workspace  (via py-sdk alias)
    #   3. py_dev_consumer -> py_publisher (via [dependency-groups])
    #   4. rust_consumer -> rust_publisher
    #   5. js_consumer  -> js_publisher
    assert summary["n_edges"] == 5, summary


def test_multilang_python_alias_edge(fresh_multilang_fixture: Path):
    """py_consumer declares 'py-sdk'; py_workspace aliases 'py-sdk' to itself."""
    runner.invoke(app, ["init", "--monorepo", str(fresh_multilang_fixture)])
    _run(["index", "--monorepo", str(fresh_multilang_fixture)])

    rows = _edges(fresh_multilang_fixture)
    alias_edge = [r for r in rows if r[0] == "py_consumer" and r[1] == "py_workspace"]
    assert len(alias_edge) == 1
    assert alias_edge[0][2] == "py-sdk"


def test_multilang_rust_edge(fresh_multilang_fixture: Path):
    runner.invoke(app, ["init", "--monorepo", str(fresh_multilang_fixture)])
    _run(["index", "--monorepo", str(fresh_multilang_fixture)])

    rows = _edges(fresh_multilang_fixture)
    assert ("rust_consumer", "rust_publisher", "rust-publisher") in rows


def test_multilang_js_edge(fresh_multilang_fixture: Path):
    runner.invoke(app, ["init", "--monorepo", str(fresh_multilang_fixture)])
    _run(["index", "--monorepo", str(fresh_multilang_fixture)])

    rows = _edges(fresh_multilang_fixture)
    assert ("js_consumer", "js_publisher", "js-publisher") in rows


@pytest.mark.parametrize(
    "b_deps",
    [
        {"optionalDependencies": {"a": "1.0.0"}},
        {"dependencies": {"a": "1.0.0"}, "optionalDependencies": {"a": "1.0.0"}},
    ],
    ids=["optional-only", "dependencies-and-optional"],
)
def test_js_optional_dependency_gives_one_edge(tmp_path: Path, b_deps: dict):
    monorepo = tmp_path / "monorepo"
    (monorepo / "a").mkdir(parents=True)
    (monorepo / "b").mkdir()
    (monorepo / "a" / "package.json").write_text(json.dumps({"name": "a", "version": "1.0.0"}))
    (monorepo / "b" / "package.json").write_text(
        json.dumps({"name": "b", "version": "0.1.0", **b_deps})
    )

    runner.invoke(app, ["init", "--monorepo", str(monorepo)])
    _run(["index", "--monorepo", str(monorepo)])

    assert _edges(monorepo) == [("b", "a", "a")]


@pytest.mark.parametrize(
    ("e_deps", "expected"),
    [
        ("[target.'cfg(unix)'.dependencies]\nc = \"0.1\"\n", [("e", "c", "c")]),
        ('[target.x86_64-unknown-linux-gnu.build-dependencies]\nc = "0.1"\n', [("e", "c", "c")]),
        (
            "[target.'cfg(unix)'.dependencies]\nc = \"0.1\"\n\n"
            "[target.'cfg(windows)'.dev-dependencies]\nc = \"0.1\"\n",
            [("e", "c", "c")],
        ),
        # `d` is declared only for the target, so this case fails without
        # target support even though `c` is also given at the top level.
        (
            '[dependencies]\nc = "0.1"\n\n'
            '[target.\'cfg(unix)\'.dependencies]\nc = "0.1"\nd = "0.1"\n',
            [("e", "c", "c"), ("e", "d", "d")],
        ),
    ],
    ids=["cfg-target", "triple-target", "two-targets", "top-level-and-target"],
)
def test_rust_target_dependency_gives_one_edge(
    tmp_path: Path, e_deps: str, expected: list[tuple[str, str, str]]
):
    monorepo = tmp_path / "monorepo"
    for name in ("c", "d", "e"):
        (monorepo / name).mkdir(parents=True)
    for name in ("c", "d"):
        (monorepo / name / "Cargo.toml").write_text(
            f'[package]\nname = "{name}"\nversion = "0.1.0"\n'
        )
    (monorepo / "e" / "Cargo.toml").write_text(
        f'[package]\nname = "e"\nversion = "0.1.0"\n\n{e_deps}'
    )

    runner.invoke(app, ["init", "--monorepo", str(monorepo)])
    _run(["index", "--monorepo", str(monorepo)])

    assert _edges(monorepo) == expected


def test_python_include_group_gives_one_edge(tmp_path: Path):
    monorepo = tmp_path / "monorepo"
    (monorepo / "app").mkdir(parents=True)
    (monorepo / "lib").mkdir()
    (monorepo / "lib" / "pyproject.toml").write_text('[project]\nname = "lib"\nversion = "0.1"\n')
    (monorepo / "app" / "pyproject.toml").write_text(
        '[project]\nname = "app"\nversion = "0.1"\n\n'
        "[dependency-groups]\n"
        'test = ["lib"]\n'
        'dev = ["ruff", {include-group = "test"}]\n'
    )

    runner.invoke(app, ["init", "--monorepo", str(monorepo)])
    _run(["index", "--monorepo", str(monorepo)])

    assert _edges(monorepo) == [("app", "lib", "lib")]


def test_multilang_dependency_groups_edge(fresh_multilang_fixture: Path):
    runner.invoke(app, ["init", "--monorepo", str(fresh_multilang_fixture)])
    _run(["index", "--monorepo", str(fresh_multilang_fixture)])

    rows = _edges(fresh_multilang_fixture)
    assert ("py_dev_consumer", "py_publisher", "py-publisher") in rows
