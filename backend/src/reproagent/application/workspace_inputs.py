"""Use one set of attachment rules at input, confirmation and research time."""

from collections.abc import Iterable

from pydantic import TypeAdapter, ValidationError

from reproagent.domain.models import ArtifactRef, MessageAttachment, OracleFile, RelativePath, TaskMessage

from .verification.oracle import MANIFEST, MAX_FILES, MAX_INPUT_BYTES

_PATH = TypeAdapter(RelativePath)


class WorkspaceInputError(ValueError):
    """The proposed file cannot be mounted in a verification workspace."""


class WorkspaceLimitExceeded(WorkspaceInputError):
    """The selected inputs are too large or numerous for the workspace."""


def _filename(path: str | None) -> str:
    if (not path or "/" in path or path.lower() in {".git", "__pycache__", MANIFEST}
            or len(path.encode()) > 255):
        raise WorkspaceInputError("附件名称不适用于实验工作区，请修改文件名后重试。")
    try:
        return _PATH.validate_python(path)
    except ValidationError:
        raise WorkspaceInputError("请使用不含路径分隔符或冒号的文件名。") from None


def _latest(messages: Iterable[TaskMessage]) -> dict[str, MessageAttachment]:
    return {_filename(item.filename): item for message in messages for item in message.attachments}


def _remaining(selected: dict[str, MessageAttachment], replacing: str | None = None) -> int:
    # Reserve two paths for verification.json and the Python entrypoint.
    if len(selected) + int(replacing is not None and replacing not in selected) > MAX_FILES - 2:
        raise WorkspaceLimitExceeded(f"实验输入最多允许 {MAX_FILES - 2} 个不同文件名。")
    return MAX_INPUT_BYTES - sum(item.size_bytes for name, item in selected.items() if name != replacing)


def upload_capacity(messages: Iterable[TaskMessage], filename: str) -> int:
    return _remaining(_latest(messages), _filename(filename))


def workspace_inputs(messages: Iterable[TaskMessage]) -> tuple[OracleFile, ...]:
    selected = _latest(messages)
    if _remaining(selected) < 0:
        raise WorkspaceLimitExceeded("同名文件只计最后一次上传，实验输入合计不能超过 16 MiB。请缩小文件后重试。")
    return tuple(
        OracleFile(path=path, artifact=ArtifactRef(
            artifact_id=item.artifact_id, sha256=item.sha256, size_bytes=item.size_bytes,
        ))
        for path, item in sorted(selected.items())
    )
