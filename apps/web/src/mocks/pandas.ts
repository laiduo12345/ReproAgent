import type { Schema } from "../api/contracts";

export const createdAt = "2026-12-08T02:00:00Z";
export const prompt = "读取含空值的 CSV 时，如何让 id 列保持可空整数类型？";

const observed = "pandas 默认将含空值的 id 列推断为 float64。";
const expected = "id 列的类型为 Int64，且保留缺失值与非空整数。";
const budget: Schema["BudgetLimits"] = {
  max_search_rounds: 2,
  max_iterations: 2,
  max_execution_ms: 60_000,
  max_tokens: 4000,
  sandbox_ttl_ms: 300_000,
};

// Stable sample version identifiers. Confirmations compare the full reference.
export function sampleVersion(
  id: string,
  kind: "goal" | "plan" | "package",
): Schema["VersionRef"] {
  return {
    object_id: `${id}-${kind}`,
    version: 1,
    content_hash: { goal: "a", plan: "b", package: "c" }[kind].repeat(64),
  };
}

export function sampleGoal(
  id: string,
  source = "sample:csv-input",
): Schema["GoalCardVersion"] {
  const version = sampleVersion(id, "goal");
  const fact = (value: string): Schema["GoalFact"] => ({
    value,
    level: "confirmed",
    source_refs: source ? [source] : [],
  });
  return {
    schema_version: 1,
    goal_id: version.object_id,
    version: version.version,
    content_hash: version.content_hash,
    task_id: id,
    created_at: createdAt,
    goal: fact(prompt),
    observed_behavior: fact(observed),
    expected_behavior: fact(expected),
    acceptance_criteria: [fact(expected)],
    reproduction_steps: [
      fact("用 pandas.read_csv 读取 sample.csv 并检查 id.dtype。"),
    ],
    research_mode: "auto_discover",
    constraints: [],
    environment: [
      {
        name: "运行环境",
        value: "Python 3.11 / pandas 2.2.3",
        level: "inferred",
        source_refs: ["agent:sample-environment"],
      },
      { name: "用户安装环境", value: null, level: "unknown", source_refs: [] },
    ],
    budget,
  };
}

export function samplePlan(id: string): Schema["PlanDraft"] {
  return {
    reference: sampleVersion(id, "plan"),
    goal_version: sampleVersion(id, "goal"),
    observed_behavior: observed,
    expected_behavior: expected,
    reproduction_steps: ["读取 sample.csv，并打印 id.dtype 和缺失值位置。"],
    source_evidence: [
      {
        evidence_id: "pandas-read-csv",
        source_url:
          "https://pandas.pydata.org/docs/reference/api/pandas.read_csv.html",
        excerpt: "样例引用：读取 CSV 时可以通过 dtype 指定列类型。",
        locator: "dtype",
        retrieved_at: createdAt,
      },
      {
        evidence_id: "nullable-int64",
        source_url: "https://pandas.pydata.org/docs/user_guide/integer_na.html",
        excerpt: "样例引用：Int64Dtype 使用 pandas.NA 表达缺失的整数值。",
        locator: "Nullable integer",
        retrieved_at: createdAt,
      },
    ],
    candidates: [
      {
        candidate_id: "read-int64",
        title: "读取 CSV 时指定 nullable Int64",
        evidence_ids: ["pandas-read-csv", "nullable-int64"],
        steps: ['df = pd.read_csv(path, dtype={"id": "Int64"})'],
        prerequisites: ["样本中的非空 ID 是有效整数。"],
      },
      {
        candidate_id: "read-int64-dtype",
        title: "使用 Int64Dtype 对象声明列类型",
        evidence_ids: ["pandas-read-csv", "nullable-int64"],
        steps: ['df = pd.read_csv(path, dtype={"id": pd.Int64Dtype()})'],
        prerequisites: ["适用于用代码构造 dtype 映射的读取入口。"],
      },
      {
        candidate_id: "convert-nullable",
        title: "读取后显式转换可空整数列",
        evidence_ids: [],
        derivation:
          "Agent 根据可空整数类型机制推导；需要进一步验证输入范围和转换语义。",
        steps: [
          "df = pd.read_csv(path)",
          'df["id"] = df["id"].astype("Int64")',
        ],
        prerequisites: ["仅处理整数和缺失值，未覆盖超出精度范围的值。"],
      },
    ],
    verification_oracle: {
      files: [],
      failure_assertions: ["默认读取后 id.dtype 为 float64。"],
      acceptance_assertions: ["id.dtype == Int64，且缺失值位置保持不变。"],
      regression_assertions: ["所有非空整数与原输入相等。"],
    },
    execution_scope: {
      writable_paths: ["reproduce.py"],
      setup_network_hosts: [],
    },
    environment_spec: {
      base_image: "python:3.11-slim",
      python_version: "3.11",
      dependencies: ["pandas==2.2.3", "numpy==1.26.4"],
      cpu_millicores: 1000,
      memory_bytes: 536_870_912,
    },
    budget,
  };
}

export const reportText =
  "ReproAgent mock: pandas CSV Int64\nBaseline: read_csv infers float64.\nFix: dtype={'id': 'Int64'} preserves missing IDs.\n";

// ZIP containing reproduce.py (read_csv with Int64 and two assertions) and sample.csv.
export const reproductionZip =
  "UEsDBBQAAAAIAAAAIQB0789YgQAAAKgAAAAMAAAAcmVwcm9kdWNlLnB5TcwxC8IwEAXgPb/iuCmBkkkchKyCu1spcpgbAmkacmdBxP9uWigIb3jwPl6a69IUKpVIAj01GhNJCUKvvjHFx1NWi0Jzzex7xwGiviuHD6aIF8Bb0fMJv86QCPcz0Wa3i3HbJ79jByEc8nB/Jkkh67wuOYnaHY9XysID3NuLJ/MDUEsDBBQAAAAIAAAAIQAgC7YZGQAAABcAAAAKAAAAc2FtcGxlLmNzdstM0clLzE3lMjQw1HFMSeTScS9KTE7lAgBQSwECFAAUAAAACAAAACEAdO/PWIEAAACoAAAADAAAAAAAAAAAAAAAgAEAAAAAcmVwcm9kdWNlLnB5UEsBAhQAFAAAAAgAAAAhACALthkZAAAAFwAAAAoAAAAAAAAAAAAAAIABqwAAAHNhbXBsZS5jc3ZQSwUGAAAAAAIAAgByAAAA7AAAAAAA";

export function sampleReport(runId: string): Schema["ReportResponse"] {
  const report = {
    artifact_id: "verification.txt",
    size_bytes: 119,
    sha256: "2665af002a4409d6d5b87651c8e6bbff593ce9e2b7fe03a0cbb4657f1dd18c01",
  };
  return {
    run_id: runId,
    report,
    artifacts: [report],
    reproduction_package: {
      artifact_id: "pandas-reproduction.zip",
      size_bytes: 372,
      sha256:
        "eba3a4ff8f70e6a1bdf8213eba1d52b3610e71cbd18c7b454eef8d9fe0c5c3d9",
    },
    verification: {
      verification_id: `${runId}-verification`,
      baseline_id: `${runId}-baseline`,
      attempt_id: `${runId}-attempt`,
      verdict: "VERIFIED_CONDITIONAL",
      conditions: ["样本仅包含整数和空值，使用 pandas 2.2.3。"],
      unverified_boundaries: ["未覆盖格式异常或超出 Int64 范围的数据。"],
      environment_setup: { status: "PASSED", assertions: [], artifacts: [] },
      baseline_reproduction: {
        status: "PASSED",
        assertions: [
          {
            assertion_id: "id-dtype",
            expected: "float64",
            observed: "float64",
            passed: true,
          },
        ],
        artifacts: [],
      },
      fix_verification: {
        status: "PASSED",
        assertions: [
          {
            assertion_id: "id-dtype",
            expected: "Int64",
            observed: "Int64",
            passed: true,
          },
          {
            assertion_id: "missing-ids",
            expected: "保留缺失值",
            observed: "缺失位置相同",
            passed: true,
          },
        ],
        artifacts: [],
      },
    },
  };
}
