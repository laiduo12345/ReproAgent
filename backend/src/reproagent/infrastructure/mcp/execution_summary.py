"""Static, public descriptions of authorized operations. Never run, import or echo model code."""
import ast
import re
import shlex
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from reproagent.domain.models import CandidateSolution, ExecutionScope, IssuePackageVersion, OracleFile
from reproagent.domain.research_events import TOOL_SUMMARIES

from .inputs import redact


@dataclass(frozen=True)
class ExecutionHints:
    """Display context only. Permission checks remain the gateway's responsibility."""

    paths: frozenset[str] = frozenset()
    dependencies: frozenset[str] = frozenset()
    steps: tuple[tuple[str, ...], ...] = ()

    @classmethod
    def from_package(cls, package: IssuePackageVersion, inputs: tuple[OracleFile, ...],
                     candidate: CandidateSolution | None = None):
        env = package.environment_spec
        deps = [*env.fixed_dependencies, *env.dependencies]
        paths = set(package.execution_scope.writable_paths)
        paths.update(item.path for item in inputs)
        if candidate and candidate.target:
            deps.extend(candidate.target.dependencies)
            deps.extend(candidate.target.remove_dependencies)
            paths.update(candidate.target.files)
        # Invalid steps are the verifier's concern. Never fail a call just to label it.
        try:
            steps = tuple(tuple(shlex.split(s)) for s in package.reproduction_steps) if candidate else ()
        except ValueError:
            steps = ()
        return cls(frozenset(paths), frozenset(deps), steps)


# Only fixed labels and names from the approved package may enter the event stream.
_PROGRAMS = {
    "ls": "列出目录内容", "find": "查找文件", "pwd": "查看工作目录", "which": "查找可执行文件",
    "cat": "读取文件内容", "head": "查看文件开头", "tail": "查看文件末尾", "wc": "统计文本大小和行数",
    "grep": "搜索文本", "rg": "搜索文本", "diff": "比较文件差异", "cmp": "比较文件内容",
    "file": "识别文件类型", "stat": "查看文件属性", "du": "统计磁盘占用", "df": "查看磁盘空间",
    "uname": "查看系统信息", "ldd": "检查动态库依赖", "curl": "发起网络请求", "wget": "请求网络资源",
    "unzip": "处理 ZIP 压缩包", "tar": "处理 tar 归档", "make": "运行 Make 任务", "cmake": "运行 CMake",
    "node": "运行 Node.js", "go": "运行 Go 工具", "cargo": "运行 Cargo", "java": "运行 Java",
}
_MODULES = {
    "ast": "分析 Python 语法树", "py_compile": "编译 Python 文件", "compileall": "批量编译 Python 文件",
    "venv": "创建 Python 虚拟环境", "json.tool": "解析 JSON", "timeit": "测量 Python 代码耗时",
}
_SUBCOMMANDS = {
    "git": {"diff": "查看 Git 差异", "status": "检查工作区状态", "log": "查看提交历史"},
    "pip": {"check": "检查 Python 依赖是否冲突", "list": "列出 Python 依赖", "freeze": "导出 Python 依赖版本",
            "show": "查看 Python 包信息", "download": "下载 Python 依赖", "wheel": "构建 Python wheel"},
    "npm": {"test": "运行 npm 测试", "ci": "按锁文件安装 npm 依赖", "run": "运行 npm 脚本"},
    "cargo": {"test": "运行 Rust 测试", "build": "构建 Rust 项目"},
    "go": {"test": "运行 Go 测试", "build": "构建 Go 项目"},
}
_PYTHON = re.compile(r"python(?:[23](?:\.\d+)?)?")
_LIBRARIES = frozenset({
    "pandas", "numpy", "scipy", "cv2", "torch", "tensorflow", "sklearn", "matplotlib", "PIL", "requests",
    "json", "csv", "sqlite3", "pathlib", "os", "sys", "platform", "importlib", "subprocess", "re",
})
_READERS = {
    "pandas.read_csv": "读取 CSV", "pandas.read_excel": "读取 Excel", "pandas.read_json": "读取 JSON",
    "pandas.read_parquet": "读取 Parquet", "numpy.load": "读取 NumPy 数据", "cv2.imread": "读取图像",
    "json.load": "解析 JSON 文件", "csv.reader": "读取 CSV", "open": "打开文件",
}


def _public_path(path: str, cwd: str, paths: frozenset[str]) -> str:
    name = str(PurePosixPath(cwd, path)).removeprefix("/workspace/")
    return redact(name) if name in paths and name.isprintable() and len(name) <= 160 else ""


def _python_code(source, paths, cwd):
    """Recognize syntax, never assert that a branch ran or that a check passed."""
    fallback = "运行内联 Python 代码"
    if len(source) > 4096:
        return fallback
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return fallback

    aliases = {}
    for statement in tree.body:
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            for item in statement.names:
                module = item.name if isinstance(statement, ast.Import) else f"{statement.module}.{item.name}"
                aliases[item.asname or item.name] = module

    def symbol(expr):
        attrs = []
        while isinstance(expr, ast.Attribute) and len(attrs) < 2:
            attrs.append(expr.attr)
            expr = expr.value
        if not isinstance(expr, ast.Name):
            return ""
        return ".".join([aliases.get(expr.id, expr.id), *reversed(attrs)])

    actions = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            actions.append("断言检查")
        elif isinstance(node, ast.Attribute) and symbol(node) in {"sys.version", "sys.version_info"}:
            actions.append("查询 Python 版本")
        elif isinstance(node, ast.Attribute) and node.attr == "__version__":
            module = symbol(node.value)
            actions.append(f"查询 {module} 版本" if module in _LIBRARIES else "查询模块版本")
        elif isinstance(node, ast.Attribute) and node.attr in {"dtype", "dtypes", "shape"}:
            actions.append("查看数据维度" if node.attr == "shape" else "查看数据类型")
        elif isinstance(node, ast.Call):
            func = symbol(node.func)
            if func in _READERS:
                file = ""
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    file = _public_path(node.args[0].value, cwd, paths)
                actions.append((_READERS[func] + " " + file).strip())
            elif func in {"os.getenv", "os.environ.get"}:
                actions.append("读取环境变量")
            elif func in {"platform.python_version", "importlib.metadata.version"}:
                actions.append("查询 Python 版本" if func.startswith("platform.") else "查询包版本")
    if actions:
        return "运行 Python 片段 · " + "、".join(list(dict.fromkeys(actions))[:3])
    libraries = list(dict.fromkeys(m for m in aliases.values() if m in _LIBRARIES))
    if libraries:
        return "运行 Python 片段 · 导入 " + "、".join(libraries[:3])
    return fallback


def _command(argv, paths, dependencies, cwd):
    if not argv:
        return None
    program = PurePosixPath(argv[0]).name
    args = list(argv[1:])
    if _PYTHON.fullmatch(program):
        while args and args[0] in {"-I", "-B", "-u", "-O", "-OO", "-s", "-S", "-E", "-q"}:
            args.pop(0)
        if args[:1] in (["--version"], ["-V"], ["-VV"]):
            return "查看 Python 版本"
        if args[:1] == ["-c"] and len(args) > 1:
            return _python_code(args[1], paths, cwd)
        if args[:1] == ["-m"] and len(args) > 1:
            program, *args = args[1:]
            if program in _MODULES:
                file = _public_path(args[0], cwd, paths) if args else ""
                return (_MODULES[program] + " " + file).strip()
            if program not in {"pip", "pytest", "unittest"}:
                return "运行 Python 模块"
        elif args and args[0].endswith(".py"):
            file = _public_path(args[0], cwd, paths)
            if file:
                return f"运行 Python 脚本 {file}"
            return "运行 Python 脚本"
        else:
            return "运行 Python 代码"
    if program == "uv" and args[:1] == ["pip"]:
        program, args = "pip", args[1:]
    if re.fullmatch(r"pip3(?:\.\d+)?", program):
        program = "pip"
    op = args[0] if args else ""
    if program in {"pip", "apt", "apt-get", "npm"} and op in {"install", "uninstall", "remove"}:
        action = "安装依赖" if op == "install" else "移除依赖"
        if program == "pip" and op == "install" and "-r" in args:
            index = args.index("-r") + 1
            file = _public_path(args[index], cwd, paths) if index < len(args) else ""
            return f"按 {file} 安装依赖" if file else "按依赖清单安装 Python 包"
        pins = [p for p in args[1:] if p in dependencies and
                re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,60}(?:==[0-9][a-zA-Z0-9.+_-]{0,30})?", p)]
        if pins:
            action += " · " + "、".join(map(redact, pins[:3])) + (" 等" if len(pins) > 3 else "")
        return f"用 {program} {action}"
    if program in {"pytest", "unittest"}:
        files = [_public_path(a.split("::", 1)[0], cwd, paths) for a in args if not a.startswith("-")]
        target = next(filter(None, files), "")
        if "-k" in args:
            return f"按名称筛选并运行 {program} 测试"
        return f"运行 {program} 测试" + (f" · {target}" if target else "")
    if program in {"cat", "head", "tail", "stat", "file", "wc", "diff", "cmp"}:
        files = [f for a in args if not a.startswith("-") and (f := _public_path(a, cwd, paths))]
        if files:
            return _PROGRAMS[program] + " · " + "、".join(files[:2])
    return _SUBCOMMANDS.get(program, {}).get(op, _PROGRAMS.get(program))


def _shell(command, paths, dependencies, cwd):
    # Only literal commands and simple command chains. Avoid guessing through shell expansion.
    if not isinstance(command, str) or len(command) > 8192:
        return None
    if "\n" in command:
        header, _, body = command.strip().partition("\n")
        doc = re.fullmatch(r"(?:\S*/)?python(?:3(?:\.\d+)?)? +(?:- +)?<< *(['\"]?)(\w{1,32})\1", header)
        if doc and (doc[1] or not any(c in body for c in "$\x60\\")):
            lines = body.splitlines()
            if len(lines) > 1 and lines[-1] == doc[2] and doc[2] not in lines[:-1]:
                return _python_code("\n".join(lines[:-1]), paths, cwd)
        return None
    if any(c in command for c in "$\x60\\\r#"):
        return None
    tokens = shlex.shlex(command, posix=True, punctuation_chars=True)
    tokens.whitespace_split = True
    try:
        parts = list(tokens)
    except ValueError:
        return None
    commands = [[]]
    for token in parts:
        if token in {"&&", "||", "|", ";"}:
            commands.append([])
        elif token in {"<", ">", ">>", "(", ")", "&"}:
            return None
        else:
            commands[-1].append(token)
    if not all(commands) or len(commands) > 4:
        return None
    labels = [_command(args, paths, dependencies, cwd) for args in commands]
    if len(labels) == 1:
        return labels[0]
    if all(labels):
        return "执行 Shell 组合命令 · " + "、".join(labels)
    return None


def command_summary(argv, hints: ExecutionHints, cwd="."):
    if len(argv) >= 3 and PurePosixPath(argv[0]).name in {"bash", "sh"} and argv[1] in {"-c", "-lc"}:
        return _shell(argv[2], hints.paths, hints.dependencies, cwd)
    return _command(argv, hints.paths, hints.dependencies, cwd)


def execution_start(name, values, scope: ExecutionScope, hints=ExecutionHints()):
    """Describe an operation after authorization without copying free-form arguments."""
    paths = hints.paths.union(scope.writable_paths)
    path = values.get("path", ".")
    if name in {"read_file", "write_file", "edit_file", "delete_file"}:
        action = {"read_file": "读取", "write_file": "写入", "edit_file": "修改", "delete_file": "删除"}[name]
        filename = path.rsplit("/", 1)[-1].lower()
        kind = "文件"
        if filename in {"requirements.txt", "pipfile", "poetry.lock", "uv.lock"}:
            kind = "依赖文件"
        elif filename.endswith(".py"):
            kind = " Python 源文件"
        elif filename in {".env", "config.yaml", "config.yml", "config.json"} or filename.endswith((".toml", ".ini", ".cfg")):
            kind = "配置文件"
        public = _public_path(path, ".", paths) if name == "read_file" else (
            redact(path) if path.isprintable() and len(path) <= 180 else ""
        )
        if public:
            if name == "read_file" and values.get("start") is None and values.get("stop") is None:
                line = values.get("anchor_line") if values.get("mode") == "indentation" else values.get("offset")
                if type(line) is int and 1 <= line <= 1_000_000_000:
                    if values.get("mode") == "indentation":
                        return f"正在读取{kind} {public} 第 {line} 行附近的代码块。"
                    if line > 1:
                        return f"正在从第 {line} 行读取{kind} {public}。"
            return f"正在{action}{kind} {public}。"
    if name == "set_variable":
        action = "取消设置" if values.get("value") is None else "设置"
        return f"正在{action}环境变量 {values['name']}。"
    if name in {"exec_cmd", "run_shell"}:
        cwd = values.get("cwd", ".")
        if name == "exec_cmd":
            argv = values["argv"]
            summary = command_summary(argv, replace(hints, paths=paths), cwd)
            if cwd == "." and tuple(argv) in hints.steps:
                label = "重跑复现命令"
                if hints.steps.count(tuple(argv)) == 1:
                    label = f"重跑复现步骤 {hints.steps.index(tuple(argv)) + 1}/{len(hints.steps)}"
                summary = label + (f" · {summary}" if summary else "")
        else:
            summary = _shell(values.get("command"), paths, hints.dependencies, cwd)
        if summary:
            return f"正在{summary}。" if len(summary) <= 240 else f"正在{summary[:239]}…"
    if name in {"list_files", "list_dir", "grep_files"}:
        target = "工作区" if path == "." else _public_path(path, ".", paths)
        if target and path != ".":
            target = f" {target} "
        if target:
            if name == "grep_files":
                include = values.get("include")
                formats = {"*.py": "Python 文件", "*.json": "JSON 文件", "*.csv": "CSV 文件"}
                match = formats.get(include) if isinstance(include, str) else None
                return f"正在搜索{target}" + (f"中的{match}。" if match else "中的文本。")
            if name == "list_dir":
                depth = values.get("depth", 2)
                if type(depth) is int and 1 <= depth <= 4:
                    return f"正在浏览{target}目录（最多 {depth} 层）。"
            else:
                return f"正在列出{target}文件。"
    if name == "read_log_slice":
        offset = values.get("offset", 1)
        if type(offset) is int and 1 <= offset <= 1_000_000_000:
            action = "筛选命令日志" if values.get("grep") else "回读命令日志"
            return f"正在从第 {offset} 行{action}。"
    if name == "apply_patch":
        # Only inspect the validated file headers, never hunk contents or context lines.
        patch = values["patch"]
        header = r"^\*\*\* (?:Add|Update|Delete) File: (.+)$" if patch.startswith("*** Begin Patch") else r"^diff --git a/(\S+) b/"
        files = re.findall(header, patch, re.MULTILINE)
        if files:
            file = _public_path(files[0], ".", paths) if len(files) == 1 else ""
            return f"正在应用补丁 · {file or str(len(files)) + ' 个文件'}。"
    return TOOL_SUMMARIES.get(name, "正在调用工具。")
