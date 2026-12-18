# 依赖准备与五例端到端验收

> 本文记录阶段 4、5 的历史条件。当前镜像与验收命令见[阶段 6](phase-6-acceptance.md)。

2026-12-18 在 WSL Ubuntu 和本机 Docker 上完成两组验收。每组五例均复现原故障，产生非空补丁，通过独立验证和额外业务检查。十个 ZIP 均离线回放得到与原运行一致的 `VERIFIED_CONDITIONAL`。裁决只覆盖本次输入、环境及检查项。

## 真实模型结果

研究与执行均使用已配置的 OpenAI 兼容接口。账本中 64 次模型请求均上报 `DeepSeek-V4.1-Flash`，累计 383,963 tokens。研究列包含澄清，执行列包含故障判定。账本没有未结算请求。网关未配置费率，实际费用未知。

| 案例 | 研究调用 | 执行调用 | tokens | 补丁 SHA-256 前缀 | 额外检查 |
| --- | ---: | ---: | ---: | --- | --- |
| [CSV 类型](../tests/e2e_cases/case_pandas_csv_dtype/reproduce.py) | 7 | 6 | 74,282 | `629401fb353b` | 缺失位置、其他列、超过浮点精确表示范围的整数 |
| [NumPy 与 OpenCV](../tests/e2e_cases/case_numpy_opencv_compat/reproduce.py) | 8 | 7 | 127,878 | `5eee69e713c1` | 固定 OpenCV 4.9.0.80，检查四个灰度像素 |
| [GBK 销售表](../tests/e2e_cases/case_encoding_or_config/reproduce.py) | 5 | 5 | 45,297 | `8b40539c50f7` | 两组城市、顺序、负金额与原始字节 |
| [重试配置](../tests/e2e_cases/case_config_priority/reproduce.py) | 5 | 5 | 49,306 | `e25f323d6c2f` | 参数优先、显式零值、缺省值、配置为零 |
| [Schema 接口](../tests/e2e_cases/case_schema_api/reproduce.py) | 9 | 7 | 87,200 | `9fd47ef5e758` | 字符串转整数，缺失、非法与空值仍须拒绝 |

前四例禁止准备阶段联网。Schema 案例从无本地 wheel 开始，经方案确认后下载 `marshmallow==3.26.1` 和传递依赖 `packaging==26.4`。文件摘要见[离线锁文件](../tests/e2e_cases/case_schema_api/wheels.lock)。OpenCV 的额外反例更换了受约束的版本，正反两种候选顺序均判为 `REPRODUCED_UNRESOLVED`。

[真实模型驱动](../tests/e2e_cases/verify_live.py)只上传原始入口和输入文件。测试程序通过 FastAPI TestClient 使用正式接口，模型完成澄清后，程序按[案例约定](../tests/e2e_cases/scenarios.py)填写目标和预算。每次审阅均检查当前版本、输入文件、候选、复现命令、镜像、写入范围、资源、依赖及网络授权。程序只在这五个测试任务内代确认。产品的两次用户确认保持不变。

[自动化回归](../tests/e2e_cases/verify_matrix.py)只替换模型应答，固定读文件、运行、编辑、重测和导出步骤。两组使用同一套真实 Worker、Docker、独立验证与打包流程。[审计程序](../tests/e2e_cases/audit_matrix.py)核对计量和工具审计，执行 ZIP 自带的回放脚本，另开断网环境从原始输入应用补丁并检查额外样本。参考编辑和额外检查均不提供给真实模型。

在 Schema 案例的离线包副本上分别替换 wheel、指定不存在的镜像、将解释器改到 `/tmp`、篡改验证脚本，四次回放都拒绝继续。补充作业租约检查后重新运行了五例自动化回归，并复核真实模型产物。真实模型调用量只计原验收轮次。

## 复跑

在仓库根目录运行。需要 Bash、Git、uv、Linux Docker 和 [开发指南](development.md)中的 OpenCV 黄金镜像。预先备好 `python:3.11-slim-bookworm`、`python:3.12-slim-bookworm`、`reproagent-golden-opencv:1` 和预装 pandas 2.2.3、NumPy 1.26.4 的 `reproagent-demo-pandas:2.2.3`。重建镜像可用于新实验，已有 ZIP 要求保留原镜像 ID。

以下准备命令使用宿主机的 Python 3 和 pip，会访问包源。已具备这些文件和镜像时可跳过。

```bash
docker build -t reproagent-demo-pandas:2.2.3 - <<'DOCKER'
FROM python:3.11-slim-bookworm
RUN python -m pip install --no-cache-dir --only-binary=:all: pandas==2.2.3 numpy==1.26.4
DOCKER
python3 -m pip download --only-binary=:all: --require-hashes --python-version 3.12 \
  -r tests/e2e_cases/case_schema_api/wheels.lock -d var/schema-wheels
```

自动化回归使用本地镜像和 wheel。每次运行指定新输出目录。

```bash
set -e
run_case() { uv run --locked --project backend python "tests/e2e_cases/$1.py" "${@:2}"; }
run_case verify_matrix var/regression --wheelhouse var/schema-wheels
for key in pandas opencv encoding config schema; do
  run_case audit_matrix "$key" "var/regression/$key"
done
```

真实模型验收需在同一 Bash 会话运行，消耗 API 额度。可使用开发指南中的 OpenAI 兼容环境变量，或在 `verify_live` 命令后加 `--settings-db /path/to/configured.sqlite3`，仅读取现有模型目录并通过本机凭据库取用相应凭据。运行前核对两个角色的默认模型和请求额度。每个任务和输出目录相互独立。

```bash
export REPROAGENT_API_MODE=real REPROAGENT_REQUEST_LIMIT=180
unset REPROAGENT_WHEELHOUSE
for key in pandas opencv encoding config schema; do
  run_case verify_live "$key" "var/live/$key"
  run_case audit_matrix "$key" "var/live/$key"
done
```

逐例查看 `audit.json`、`report.json` 和 `reproduction.zip`。只在可信的本地输出上执行审计。输出目录还含任务数据库和原始对话，勿提交到仓库。生成后应保留同一镜像以供离线回放。
