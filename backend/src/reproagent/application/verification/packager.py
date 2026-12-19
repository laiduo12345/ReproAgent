"""Assemble a portable replay archive and publish it through the artifact port."""

from collections.abc import Callable
from hashlib import sha256
from importlib.resources import files
import json
from pathlib import Path
import re
from tempfile import TemporaryFile

from reproagent.infrastructure.storage.resources import account_archive, current_run
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.utils import parse_wheel_filename
from packaging.requirements import InvalidRequirement, Requirement

from reproagent.domain.enums import VerificationStageStatus, VerificationVerdict
from reproagent.domain.models import (
    ArtifactRef, EnvironmentSpec, RunManifest, SolutionAttempt, VerificationOracle, VerificationResult,
    canonical_json_bytes,
)
from reproagent.domain.ports import ArtifactIntegrityError, ArtifactStore, RunnerError

from .replay import result_signature
from .runner import reproduction_argv


_BLOCK = 1024 * 1024
_IMAGE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]*(?:@sha256:[0-9a-f]{64})?")
_WHEEL = re.compile(r"[A-Za-z0-9_.+-]+\.whl")


class ReproductionPackager:
    def __init__(
        self, artifacts: ArtifactStore, *, wheelhouse: Path | None = None, image_archive: Path | None = None,
        environment_lock: Callable[[str], dict] | None = None,
    ) -> None:
        self._artifacts = artifacts
        self._wheelhouse = wheelhouse
        self._image_archive = image_archive
        self._environment_lock = environment_lock

    async def _copy_artifact(self, archive: ZipFile, name: str, artifact: ArtifactRef) -> None:
        digest = sha256()
        size = 0
        with archive.open(name, "w", force_zip64=True) as target:
            async for block in self._artifacts.iter_bytes(artifact.artifact_id):
                size += len(block)
                if size > artifact.size_bytes:
                    raise ArtifactIntegrityError("An exported artifact exceeds its recorded size.")
                digest.update(block)
                target.write(block)
        if size != artifact.size_bytes or digest.hexdigest() != artifact.sha256:
            raise ArtifactIntegrityError("An exported artifact differs from its recorded digest or size.")

    @staticmethod
    def _copy_file(archive: ZipFile, name: str, path: Path) -> str:
        digest = sha256()
        with path.open("rb") as source, archive.open(name, "w", force_zip64=True) as target:
            for block in iter(lambda: source.read(_BLOCK), b""):
                digest.update(block)
                target.write(block)
        return digest.hexdigest()

    async def _read_report(self, report: ArtifactRef) -> dict:
        limit = 16 * _BLOCK
        if report.size_bytes > limit:
            raise RunnerError("The structured report exceeds the replay archive limit.")
        data = bytearray()
        async for block in self._artifacts.iter_bytes(report.artifact_id):
            data.extend(block)
            if len(data) > report.size_bytes:
                raise ArtifactIntegrityError("The report exceeds its recorded size.")
        if len(data) != report.size_bytes or sha256(data).hexdigest() != report.sha256:
            raise ArtifactIntegrityError("The report differs from its recorded digest or size.")
        return json.loads(data)

    @staticmethod
    def _environment(environment: EnvironmentSpec, *, replayable: bool) -> dict:
        # Project known fields, never copy user prose, URLs, paths or runner arguments into the manifest.
        image = environment.base_image if _IMAGE.fullmatch(environment.base_image) else None
        if image and any(part in {"", ".", ".."} for part in image.split("/")):
            image = None
        version = environment.python_version
        if version and not re.fullmatch(r"\d+(?:\.\d+){1,2}", version):
            version = None
        dependencies = []
        for item in environment.dependencies:
            try:
                requirement = Requirement(item)
            except InvalidRequirement:
                requirement = None
            if requirement is None or requirement.url or requirement.marker:
                if replayable:
                    raise RunnerError("Replay dependencies must be offline package requirements.")
                continue
            dependencies.append(str(requirement))
        if replayable and (image is None or (environment.python_version and version is None)):
            raise RunnerError("Replay needs a portable Docker image reference and Python version.")
        return {
            "base_image": image, "python_version": version, "dependencies": dependencies,
            **environment.model_dump(include={"cpu_millicores", "memory_bytes", "disk_bytes"}),
        }

    def _wheels(self) -> tuple[Path, ...]:
        entries = tuple(sorted(self._wheelhouse.iterdir())) if self._wheelhouse and self._wheelhouse.is_dir() else ()
        if not entries or any(
            item.is_symlink() or not item.is_file() or not _WHEEL.fullmatch(item.name) for item in entries
        ):
            raise RunnerError("Exporting this environment requires its dedicated offline wheel directory.")
        return entries

    async def build_package(self, manifest: RunManifest, report: ArtifactRef) -> ArtifactRef:
        manifest = RunManifest.model_validate(manifest)
        data = await self._read_report(report)
        plan = data["replay"]
        oracle = VerificationOracle.model_validate(plan["oracle"])
        primary = VerificationResult.model_validate(next(
            item for item in data["verifications"] if item["verification_id"] == data["primary_verification_id"]
        ))
        attempts = tuple(SolutionAttempt.model_validate(item) for item in data["attempts"])
        chosen = next((item for item in attempts if item.attempt_id == primary.attempt_id), None)
        if (
            data["schema_version"] != 1
            or data["task_id"] != manifest.task_id or data["run_id"] != manifest.run_id
            or data["baseline"]["package_version"] != manifest.package_version.model_dump(mode="json")
            or primary.baseline_id != manifest.baseline_id or primary.attempt_id != manifest.attempt_id
            or oracle.oracle_id != manifest.oracle_id or oracle.bundle_hash != manifest.oracle_bundle_hash
            or EnvironmentSpec.model_validate(plan["environment_spec"]) != manifest.environment_spec
            or manifest.patch != (chosen.patch if chosen else None)
        ):
            raise RunnerError("The report, replay manifest and selected patch refer to different runs.")

        replayable = primary.verdict is VerificationVerdict.NOT_REPRODUCED or (
            primary.fix_verification.status in (VerificationStageStatus.PASSED, VerificationStageStatus.FAILED)
            and primary.verdict in (
                VerificationVerdict.VERIFIED_CONDITIONAL, VerificationVerdict.REPRODUCED_UNRESOLVED,
            )
        )
        v2 = manifest.schema_version >= 2
        if bool(oracle.public_inputs) != (manifest.schema_version == 3):
            raise RunnerError("Public inputs must be bound to the v3 replay format.")
        locks = {}
        if v2:
            locks = {"baseline_lock": data["baseline"].get("environment_lock"),
                     "candidate_lock": chosen.environment_lock.model_dump(mode="json")
                     if chosen and chosen.environment_lock else None}
            if any(locks[key] != manifest.model_dump(mode="json").get(key) for key in locks):
                raise RunnerError("The report and manifest describe different environment locks.")
            if not locks["baseline_lock"] or (chosen and not locks["candidate_lock"]):
                replayable = False
            if replayable and any(
                not self._wheelhouse or not (self._wheelhouse / item["filename"]).is_file()
                or (self._wheelhouse / item["filename"]).is_symlink()
                for lock in locks.values() if lock for item in lock["files"]
            ):
                replayable = False
        environment = self._environment(manifest.environment_spec, replayable=replayable)
        if replayable and self._image_archive and not manifest.image_digest:
            raise RunnerError("An archived Docker image must have its original image ID.")
        commands = reproduction_argv(tuple(plan["reproduction_steps"])) if replayable else ()
        refs = [*manifest.artifacts, *(item.artifact for item in oracle.files)]
        for item in attempts:
            refs.extend(item.artifacts)
            if item.patch is not None:
                refs.append(item.patch)
        for result in data["verifications"]:
            for stage_name in ("environment_setup", "baseline_reproduction", "fix_verification"):
                stage = result[stage_name]
                refs.extend(ArtifactRef.model_validate(item) for item in stage["artifacts"])
                refs.extend(
                    ArtifactRef.model_validate(item["evidence"]) for item in stage["assertions"] if item["evidence"]
                )
        refs.extend(ArtifactRef.model_validate(item) for item in data["baseline_logs"])

        with TemporaryFile() as temporary, account_archive(temporary) as stream:
            with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
                input_metadata = {}
                if manifest.schema_version == 3:
                    from reproagent.application.public_inputs import references
                    encoded = canonical_json_bytes(plan["oracle"]["public_inputs"])
                    archive.writestr("inputs/manifest.json", encoded)
                    input_metadata["input_set_ref"] = {"sha256": sha256(encoded).hexdigest(), "size_bytes": len(encoded)}
                    input_metadata["disk_enforcement"] = "workspace-export"
                    environment["disk_bytes"] = manifest.input_disk_bytes
                    for item in references(oracle.public_inputs):
                        name = f"inputs/blobs/{item.sha256}"
                        if name not in archive.namelist():
                            await self._copy_artifact(archive, name, item)
                archive.writestr("report.json", canonical_json_bytes(data))
                for ref in dict.fromkeys(refs):
                    name = f"artifacts/{ref.sha256}"
                    if name not in archive.namelist():
                        await self._copy_artifact(archive, name, ref)
                    elif await self._artifacts.verify_integrity(ref.artifact_id) != ref:
                        raise ArtifactIntegrityError("A duplicate artifact reference does not match its index.")
                if manifest.patch:
                    await self._copy_artifact(archive, "changes.patch", manifest.patch)
                wheels = {
                    f"wheels/{wheel.name}": self._copy_file(archive, f"wheels/{wheel.name}", wheel)
                    for wheel in (self._wheels() if not v2 and replayable and environment["dependencies"] else ())
                }
                if v2 and replayable:
                    for selection in locks.values():
                        if not selection:
                            continue
                        for package in selection["files"]:
                            name = package["filename"]
                            target = "packages/" + name
                            if target not in wheels:
                                wheels[target] = self._copy_file(archive, target, self._wheelhouse / name)
                            if wheels[target] != package["sha256"]:
                                raise ArtifactIntegrityError("Frozen dependency changed before packaging.")
                image_sha = (
                    self._copy_file(archive, "image.tar", self._image_archive)
                    if replayable and self._image_archive else None
                )
                replay_plan = {
                    **locks,
                    "oracle": plan["oracle"],
                    "reproduction_argv": commands,
                    "max_execution_ms": plan["max_execution_ms"],
                    "expected": result_signature(primary.model_dump(mode="json")),
                }
                if oracle.rules and chosen:
                    replay_plan["target"] = plan["targets"][chosen.candidate_id]
                    replay_plan["supplements"] = [s.model_dump(mode="json") for s in primary.fix_verification.supplements]
                if plan.get("failure_assessment"):
                    replay_plan["failure_assessment"] = plan["failure_assessment"]
                else:
                    replay_plan["original_failure"] = plan["observed_behavior"]
                replay_bytes = canonical_json_bytes(replay_plan)
                archive.writestr("replay-plan.json", replay_bytes)
                archive.write(Path(__file__).with_name("replay.py"), "replay.py")
                workspace_helper = files("reproagent.infrastructure.sandbox").joinpath("_workspace.py").read_bytes()
                archive.writestr("workspace.py", workspace_helper)
                lock = None
                if not v2 and replayable and self._environment_lock and manifest.image_digest:
                    lock = self._environment_lock(manifest.image_digest)
                    expected = {f"wheels/{name}": digest for name, digest in lock.pop("wheels").items()}
                    if expected != wheels:
                        raise ArtifactIntegrityError("Frozen wheels changed before packaging.")
                    lock["packages"] = [f"{name}=={version}" for name, version, *_ in
                                        (parse_wheel_filename(Path(path).name) for path in wheels)]
                meter = current_run.get()
                archive.writestr("run-manifest.json", canonical_json_bytes({
                    **({"disk_mode": meter.disk_mode} if meter and meter.disk_mode else {}),
                    "schema_version": manifest.schema_version,
                    **input_metadata,
                    **locks,
                    "package_content_hash": manifest.package_version.content_hash,
                    "environment_spec": environment,
                    "image_digest": manifest.image_digest,
                    "environment_lock": lock,
                    "image_archive_sha256": image_sha,
                    "wheel_sha256": {} if v2 else wheels,
                    **({
                        "package_sha256": wheels,
                        "baseline_lock_sha256": manifest.baseline_lock.digest if manifest.baseline_lock else None,
                        "candidate_lock_sha256": manifest.candidate_lock.digest if manifest.candidate_lock else None,
                    } if v2 else {}),
                    "patch": (
                        {"sha256": manifest.patch.sha256, "size_bytes": manifest.patch.size_bytes}
                        if manifest.patch else None
                    ),
                    "oracle_bundle_hash": oracle.bundle_hash,
                    "replay_plan_sha256": sha256(replay_bytes).hexdigest(),
                    "workspace_helper_sha256": sha256(workspace_helper).hexdigest(),
                    "report_sha256": report.sha256,
                    "verdict": primary.verdict.value,
                    "replay_commands": [["python3", "replay.py"]] if replayable else [],
                    "conditions": ["Use the recorded image, locked dependencies, optional patch and frozen Oracle."],
                    "unverified_boundaries": [
                        "Other environments and behavior beyond the frozen assertions were not verified.",
                        *(["Evidence only. No complete replay is available."] if not replayable else []),
                    ],
                    "replayable": replayable,
                }))
            stream.seek(0)

            async def archive_chunks():
                for block in iter(lambda: stream.read(_BLOCK), b""):
                    yield block

            return await self._artifacts.publish(archive_chunks(), media_type="application/zip")
