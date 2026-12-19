"""Validation shared by plan submission, recovery and confirmation of offline experiments."""

import re
import shlex
from pathlib import PurePosixPath


def offline_trigger_problem(steps: tuple[str, ...]) -> dict | None:
    """Experiment setup runs once, before the independent offline trigger."""
    for index, step in enumerate(steps, 1):
        try:
            argv = shlex.split(step)
        except ValueError:
            argv = []
        if not argv or not argv[0]:
            return {"code": "invalid_trigger_argv", "step": index, "message": "复现命令无法解析，请使用 POSIX 引号包住包含空格的参数。"}
        program = PurePosixPath(argv[0])
        name, args = program.name, argv[1:]
        if re.fullmatch(r"python[0-9.]*", name) and "-m" in args:
            pos = args.index("-m")
            if all(flag.startswith("-") and flag != "-c" for flag in args[:pos]) and len(args) > pos + 1:
                name, args = args[pos + 1], args[pos + 2:]
        if (name in {"venv", "virtualenv", "ensurepip"} or
                (re.fullmatch(r"pip[0-9.]*|apt(-get)?|uv|poetry|conda", name)
                 and any(arg in {"install", "download", "update", "sync", "venv"} for arg in args)) or
                {".venv", "venv"}.intersection(program.parts)):
            return {"code": "offline_trigger_contains_setup", "step": index,
                    "message": "依赖在准备阶段已安装至 /deps，复现和独立验证均断网。"
                               "请移除环境创建和安装步骤，使用 python 直接运行程序。"}
    return None
