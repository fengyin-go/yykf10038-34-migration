"""Pytest conftest：提供测试客户端和隔离的存储环境。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# 将 backend 目录加入路径以便 import
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.main import app
from app.runtime import BACKEND_MEMORY, runtime
from app.store import store


@pytest.fixture(autouse=True)
def isolated_storage(tmp_path: Path):
    """每个测试用独立的 SQLite 库和流水，默认从内存旧端开始。"""
    previous = (runtime.var_dir, runtime.db_path, runtime.backend)
    runtime.configure(
        var_dir=tmp_path / "var",
        db_path=tmp_path / "var" / "patrol.sqlite3",
        backend=BACKEND_MEMORY,
        persist=False,
    )
    store.reset()
    yield
    runtime.configure(
        var_dir=previous[0], db_path=previous[1], backend=previous[2], persist=False
    )
    store.reset()


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def store_fixture():
    return store
