"""Staging never creates a message or changes an active job."""
from contextlib import closing
from time import time
from uuid import uuid4

from reproagent.application.workspace_inputs import WorkspaceInputError, WorkspaceLimitExceeded, _filename
from reproagent.domain.models import MessageAttachment
from reproagent.infrastructure.storage.budget_defaults import task_resources
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.resources import retained_bytes

MAX = 64 * 1024 * 1024


def stage(path, task_id, filename, data):
    name = _filename(filename)
    now, upload_id = int(time()), uuid4().hex
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM pending_uploads WHERE expires <= ?", (now,))
        count, used = db.execute(
            "SELECT count(*),coalesce(sum(length(content)),0) FROM pending_uploads WHERE task_id=?", (task_id,)
        ).fetchone()
        if count >= 252 or used + len(data) > MAX * 2 or len(data) > MAX:
            raise WorkspaceLimitExceeded("暂存空间不足，请移除不需要的附件。")
        limits = task_resources(db, task_id)
        if limits and retained_bytes(db, task_id) + len(data) > limits.disk_bytes:
            raise WorkspaceLimitExceeded("上传后会超过本任务磁盘额度，请减小附件或调整额度。")
        db.execute("INSERT INTO pending_uploads VALUES(?,?,?,?,?)", (upload_id, task_id, name, data, now + 86400))
        db.execute("COMMIT")
    return upload_id


async def materialize(services, task_id, ids):
    if not ids:
        return ()
    if len(set(ids)) != len(ids) or len(ids) > 126:
        raise WorkspaceInputError("附件重复或超过数量限制。")
    files = {}
    with closing(connect(services.tasks.path)) as db:
        for identifier in ids:
            row = db.execute("SELECT filename,content FROM pending_uploads WHERE task_id=? AND upload_id=? AND expires>?",
                             (task_id, identifier, int(time()))).fetchone()
            if row is None:
                raise WorkspaceInputError("附件暂存已过期，请重新上传。")
            if row[0] in files:
                raise WorkspaceInputError("同一条消息中存在同名文件，请改名后上传。")
            files[row[0]] = row[1]
    if sum(map(len, files.values())) > MAX:
        raise WorkspaceLimitExceeded("附件合计不能超过 64 MiB。")
    result = []
    for name, data in files.items():
        async def chunks(content=data):
            yield content
        ref = await services.artifacts.publish(chunks(), media_type="application/octet-stream")
        result.append(MessageAttachment(**ref.model_dump(), filename=name))
    return tuple(result)


def consume(db, task_id, ids):
    for identifier in ids:
        if not db.execute("DELETE FROM pending_uploads WHERE task_id=? AND upload_id=?",
                          (task_id, identifier)).rowcount:
            raise WorkspaceInputError("附件已使用或失效，请刷新后重试。")
