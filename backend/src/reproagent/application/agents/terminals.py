"""Host-validated terminal calls. These tools never invoke an MCP server."""

import ast
import re
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from typing import Self

from pydantic import AliasChoices, BaseModel, Field, ValidationError, model_validator

from reproagent.application.verification.oracle import MANIFEST
from reproagent.domain.models import BusinessRule, CandidateSolution, EnvironmentSpec, ExecutionScope, NonEmptyStr, RelativePath
from reproagent.domain.ports import RunnerError
from reproagent.domain.reproduction import offline_trigger_problem
from reproagent.infrastructure.mcp.inputs import redact


@dataclass(frozen=True, slots=True)
class TerminalTool[T: BaseModel]:
    name: str
    description: str
    schema: type[T]
    check: Callable[[T], Awaitable[str | dict | None]] | None = None

    async def validate(self, arguments: str) -> T | dict:
        try:
            value = self.schema.model_validate_json(arguments, strict=True)
        except ValidationError as error:
            # Never echo the submitted object, provider diagnostics or exception messages.
            return {"code": "invalid_arguments", "issues": [
                {"path": issue["loc"], "type": issue["type"], "msg": redact(issue["msg"])[:240]}
                for issue in error.errors(include_input=False, include_context=False)
            ]}
        if self.check and (problem := await self.check(value)):
            return problem if isinstance(problem, dict) else {"code": redact(problem)[:300]}
        return value


# Keep the original draft schema names. ResearchAttempts keys existing checkpoints by class name.
class _OracleDraft(BaseModel):
    path: RelativePath
    script: str = Field(min_length=1, max_length=20_000)
    acceptance_assertions: tuple[NonEmptyStr, ...] = Field(min_length=1)
    regression_assertions: tuple[NonEmptyStr, ...] = ()

    def check_entrypoint(self, input_paths: Collection[str]) -> None:
        if self.path == MANIFEST or self.path in input_paths:
            raise RunnerError("The Oracle entrypoint conflicts with an approved input filename.")
        try:
            if not self.path.endswith(".py"):
                raise ValueError
            compile(self.script, self.path, "exec")
        except (SyntaxError, ValueError):
            raise RunnerError("Research returned an invalid Python oracle draft") from None

    @model_validator(mode="after")
    def check_assertion_ids(self) -> Self:
        # Match OracleFreezer before publishing a draft for user review.
        ids = self.acceptance_assertions + self.regression_assertions
        if len(set(ids)) != len(ids) or any(not item.strip() for item in ids):
            raise ValueError("Assertion IDs must be nonblank and unique.")
        return self


class _ProposedSolution(CandidateSolution):
    equivalent_fix: str | None = Field(default=None, max_length=100)


class _ResearchDraft(BaseModel, extra="forbid", str_strip_whitespace=True):
    candidates: tuple[_ProposedSolution, ...] = Field(default=(), max_length=5)
    environment_spec: EnvironmentSpec | None = None
    reproduction_steps: tuple[str, ...] = ()
    proposed_scope: ExecutionScope | None = None
    oracle: _OracleDraft | None = None
    questions: tuple[NonEmptyStr, ...] = ()

    @model_validator(mode="after")
    def check_result(self) -> Self:
        if "candidates" not in self.model_fields_set and not self.questions:
            raise ValueError("Return candidates or questions, using an explicit empty candidates array for no solution.")
        return self


def validate_function(source, name, arguments):
    tree = ast.parse(source)
    compile(tree, "<rule>", "exec")
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name]
    if len(functions) != 1 or [a.arg for a in functions[0].args.args] != arguments:
        raise ValueError(f"Define {name}({', '.join(arguments)})")
    args = functions[0].args
    if args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg or functions[0].decorator_list:
        raise ValueError("Use a plain function with the requested parameters.")
    returns = [node.value for node in ast.walk(functions[0]) if isinstance(node, ast.Return)]
    if not returns:
        raise ValueError("Return the list of values.")
    if name == "observed" and not any(isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
                                      and node.id in arguments for node in ast.walk(functions[0])):
        raise ValueError("Read stdout or stderr from the supplied independent observation.")
    if name == "observed" and all(isinstance(value, (ast.List, ast.Tuple)) and
                                  all(isinstance(item, ast.Constant) for item in value.elts)
                                  for value in returns):
        raise ValueError("Measure actual values instead of returning constants.")
    return tree


class ObservationDraft(BaseModel, extra="forbid"):
    reason: NonEmptyStr
    observed: str | None = Field(default=None, max_length=20000)

    @model_validator(mode="after")
    def parser(self):
        if self.observed is not None:
            try:
                validate_function(self.observed, "observed", ["stdout", "stderr"])
            except SyntaxError as exc:
                raise ValueError(exc.msg) from None
        return self


class LayeredDraft(BaseModel, extra="forbid"):
    rules: tuple[BusinessRule, ...] = Field(min_length=1, max_length=32)
    expected: str = Field(min_length=1, max_length=20000)
    observed: str | None = Field(default=None, max_length=20000)

    def check_entrypoint(self, input_paths):
        if set(input_paths).intersection({MANIFEST, "expected.py", "observed.py", "trigger.json"}):
            raise RunnerError("Reserved verification filename in inputs.")
        try:
            tree = validate_function(self.expected, "expected", [])
            # Catch literal, hand-calculated arrays. Explicit user answers remain valid.
            for fn in tree.body:
                if not isinstance(fn, ast.FunctionDef) or fn.name != "expected":
                    continue
                for node in fn.body:
                    if isinstance(node, ast.Return) and isinstance(node.value, ast.List):
                        if len(node.value.elts) != len(self.rules):
                            raise ValueError("Return exactly one expected value per rule.")
                        for rule, expr in zip(self.rules, node.value.elts):
                            if rule.mode != "explicit" and isinstance(expr, (ast.List, ast.Tuple, ast.Dict)):
                                try:
                                    ast.literal_eval(expr)
                                except ValueError:
                                    continue
                                raise ValueError("Compute derived reference data from input at runtime.")
            if self.observed is not None:
                validate_function(self.observed, "observed", ["stdout", "stderr"])
            if any(r.mode == "exploratory" for r in self.rules) != (self.observed is None):
                raise ValueError("Omit observed only for exploratory output parsing.")
        except (ValueError, SyntaxError) as exc:
            raise RunnerError(str(exc)) from None


class LayeredPlan(_ResearchDraft):
    oracle: LayeredDraft | None = None


def target_problem(draft):
    def normalize(name):
        return re.sub(r"[-_.]+", "-", name.lower())
    fixed = {normalize(pin.split("==")[0]) for pin in draft.environment_spec.fixed_dependencies}
    writable = draft.proposed_scope.writable_paths
    for proposal in draft.candidates:
        target = proposal.target
        if not target:
            return "Every candidate needs a structured target."
        names = [normalize(pin.split("==")[0]) for pin in (*target.dependencies, *target.remove_dependencies)]
        if len(names) != len(set(names)) or fixed.intersection(names):
            return "Target conflicts with immutable dependencies or duplicates a change. Remove that candidate."
        if any(not any(root == "." or path == root or path.startswith(root + "/") for root in writable)
               for path in target.files):
            return "Target files must be covered by writable_paths."
        if any(key not in draft.proposed_scope.experiment.variables for key, _ in target.variables):
            return "Only approved variables may change."
    return None


def submit_plan(
    evidence_ids: Collection[str], *,
    check_environment: Callable[[EnvironmentSpec | None, ExecutionScope | None], Awaitable[str | None]] | None = None,
    input_paths: Collection[str] = (),
) -> TerminalTool:
    """Use a live collection of host-registered evidence and the task's preflight, when applicable."""
    async def check(draft: _ResearchDraft) -> str | dict | None:
        unknown = sorted({key for item in draft.candidates for key in item.evidence_ids if key not in evidence_ids})
        if unknown:
            return {"code": "unknown_evidence_id", "ids": [redact(key)[:120] for key in unknown[:16]]}
        if draft.oracle:
            try:
                draft.oracle.check_entrypoint(input_paths)
            except RunnerError as exc:
                if isinstance(draft.oracle, LayeredDraft):
                    return {"code": "invalid_rule", "message": redact(str(exc))[:200]}
                try:
                    compile(draft.oracle.script, "<oracle>", "exec")
                except SyntaxError as exc:
                    return {"code": "invalid_oracle", "line": exc.lineno, "message": redact(exc.msg)[:160]}
                except ValueError:
                    pass
                return {"code": "invalid_oracle", "message": "Check file extension and conflicting input names."}
        if draft.candidates and draft.proposed_scope and draft.proposed_scope.experiment:
            if problem := offline_trigger_problem(draft.reproduction_steps):
                return problem
        if draft.candidates and check_environment:
            if problem := await check_environment(draft.environment_spec, draft.proposed_scope):
                return {"code": "environment_preflight_failed", "message": redact(str(problem))[:240]}
        return None

    return TerminalTool("submit_plan", "Submit the research draft with verified citations.", _ResearchDraft, check)


class RepairSummary(BaseModel, extra="forbid", str_strip_whitespace=True):
    summary: str = Field(min_length=1, max_length=4096)


def finish_repair(ready: Callable[[], Awaitable[bool]]) -> TerminalTool:
    """The host checks the sandbox, then the independent verifier still decides acceptance."""
    async def check(_: RepairSummary) -> str | None:
        return None if await ready() else "repair_checks_incomplete"

    return TerminalTool("finish_repair", "Submit the current sandbox changes for verification.", RepairSummary, check)


class BlockerReport(BaseModel, extra="forbid", str_strip_whitespace=True):
    description: str = Field(min_length=1, max_length=4096, validation_alias=AliasChoices("reason", "description"))


report_blocker = TerminalTool("report_blocker", "Describe the unresolved blocker.", BlockerReport)


def repair_terminals(check: Callable[[RepairSummary], Awaitable[str | None]]) -> tuple[TerminalTool, ...]:
    return (
        TerminalTool("finish_attempt", "Submit actual changes. Explain any failed or skipped checks in summary.",
                     RepairSummary, check),
        report_blocker,
    )
