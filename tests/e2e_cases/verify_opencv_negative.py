"""Test a downloaded home-page OpenCV run, preserving the original frozen business rules."""
from importlib import import_module
from io import BytesIO
from pathlib import Path
import os
import shutil
import sys
import tarfile
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

engine = import_module("reproagent.application.verification.replay")


def wrong_conversion(snapshot):
    output = BytesIO()
    with tarfile.open(fileobj=BytesIO(snapshot)) as original, tarfile.open(fileobj=output, mode="w") as edited:
        for member in original:
            if not member.isfile():
                edited.addfile(member)
                continue
            data = original.extractfile(member).read()
            if member.name == "reproduce.py":
                # Legitimate shape, dtype, process status and dependencies. Only the pixel results are wrong.
                changed = data.replace(b"cv2.COLOR_BGR2GRAY", b"cv2.COLOR_RGB2GRAY")
                assert changed != data, "Unexpected input program"
                data = changed
            member.size = len(data)
            edited.addfile(member, BytesIO(data))
    return output.getvalue()


def verify(root):
    run = engine.replay_layers
    negatives = []

    def inject(base, private, image, environment, plan, workspace, original, candidate, deadline):
        args = base, private, image, environment
        bad = wrong_conversion(candidate)
        # First use the real candidate contract. A hidden code change must be rejected.
        drift = run(*args, plan, workspace, original, bad, deadline)
        assert any(c["id"] == "system.files" and not c["passed"] for c in drift), drift
        negatives.append("unexpected file change")
        # Then explicitly declare that change in a separate negative control. Only its file scope differs.
        target = {**plan["target"], "files": [*plan["target"]["files"], "reproduce.py"]}
        with TemporaryDirectory(dir=private) as temp:
            scratch = Path(temp)
            shutil.copytree(private / "oracle", scratch / "oracle")
            shutil.copytree(private / "packages", scratch / "packages", copy_function=os.link)
            wrong = run(base, scratch, image, environment, {**plan, "target": target},
                        workspace, original, bad, deadline)
        assert all(c["passed"] for c in wrong if c["id"].startswith("system.")), wrong
        assert any(c["id"].startswith("business.") and not c["passed"] for c in wrong), wrong
        print("Rejected conversion", [c for c in wrong if not c["passed"]])
        negatives.append("wrong channel order with exit 0")
        return run(*args, plan, workspace, original, candidate, deadline)

    with patch.object(engine, "replay_layers", inject):
        assert engine.replay(root)["verdict"] == "VERIFIED_CONDITIONAL"
    assert len(negatives) == 2
    print("PASS: original replay and both negative controls", negatives)


if __name__ == "__main__":
    with TemporaryDirectory() as directory, ZipFile(sys.argv[1]) as bundle:
        bundle.extractall(directory)
        verify(Path(directory))
