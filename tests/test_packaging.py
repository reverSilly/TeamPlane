"""发布包依赖：启动路径导入的第三方包必须在 pyproject 里声明。"""
from __future__ import annotations

import tomllib
from pathlib import Path


def test_runtime_dependencies_are_declared_for_a_fresh_install():
    root = Path(__file__).resolve().parent.parent
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    declared = "\n".join(project["dependencies"])
    # 这三个包在 app.main 启动链路上被直接导入；漏声明会让组员
    # `pip install -e .` 成功后仍在 import 阶段崩掉。
    for package in ("pydantic-ai-slim", "python-pptx", "tenacity"):
        assert package in declared, f"pyproject.toml 缺少运行时依赖：{package}"