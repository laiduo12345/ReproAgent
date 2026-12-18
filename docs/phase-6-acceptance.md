# 阶段 6 验收记录

2026-12-18 在 Ubuntu WSL 2 和本机 Docker 上完成两组验收。五例自动化回归和五例真实模型运行均通过原故障复现、独立验证、额外业务检查和 ZIP 离线回放。裁决为 `VERIFIED_CONDITIONAL`，仅适用于冻结的输入、环境和断言。

## 真实模型与检查结果

研究和执行使用 OpenAI 兼容接口，返回的模型名为 `DeepSeek-V4.1-Flash`。每个案例使用独立测试库。程序仅在输入摘要、解释器、固定依赖、包源、写入路径、触发命令与预算符合[案例约定](../tests/e2e_cases/scenarios.py)时自动确认。日常任务仍由用户审阅。

| 案例 | 研究请求 | 执行请求 | tokens | 独立复核 |
| --- | ---: | ---: | ---: | --- |
| OpenCV | 8 | 15 | 141,373 | Python 3.11.18 和 OpenCV 4.9.0.80 不变，四个像素符合预期 |
| pandas | 7 | 11 | 99,036 | 空值、负数、其他列和超过浮点精度的整数均保留 |
| GBK | 6 | 13 | 85,110 | 另一组城市和负金额读取正确，输入不变 |
| 配置优先级 | 6 | 10 | 65,561 | 显式零值、配置为零以及缺省值 |
| marshmallow | 12 | 14 | 125,457 | 字符串转整数，缺失、非法和空值仍被拒绝 |

成功的五次运行共 102 次模型调用、516,537 tokens。首次 GBK 方案把解释器当作 Python 包，验收程序拒绝代确认。修正预检后重新生成方案。计入首次尝试后共 115 次调用、631,991 tokens。计量未提供美元费用。真实模型验收允许用本地缓存复用与 PyPI 索引摘要相符的 wheel。额外的 six 和 Debian hello 测试直接下载包。

[OpenCV 输入](../tests/e2e_cases/case_numpy_opencv_compat/reproduce.py)直接导入 NumPy 和 cv2。原始环境安装 NumPy 2.1.0 后在导入 cv2 时触发 `numpy.core.multiarray failed to import`。模型只调整 requirements.txt，选择 NumPy 1.26.4。灰度结果为 `[[0, 29], [150, 76]]`。独立的双候选测试交换顺序后裁决一致，升级 OpenCV 的对照候选虽然能运行，仍因违反版本断言被拒绝。生产流程没有预置修复版本。

## 补充检查与边界

- [实验沙箱测试](../backend/tests/test_experiments.py)覆盖容器内 UID 0、准备输入只读、无宿主挂载、无外部网卡、资源限制、租约撤销、下载限额与换版审批、环境重置、纯变量变更、缺少匹配 wheel、越权文件和锁文件篡改。独立运行进程为 UID 10001，有效 Linux 能力为零。容器使用 Docker 默认隔离，未修改引擎设置。
- 通过 pip、apt-get 安装、卸载和重装 six 与 hello，在干净断网容器中重建并运行。首批只支持 PyPI 二进制 wheel 与 Debian Bookworm main 二进制包。仅记录可核验的安装文件、许可变量和项目补丁。任意系统改动、其他虚拟环境与源码构建均不随 ZIP 交付。
- 真实模型的五个 ZIP 已用随包脚本断网回放。加强解释器隔离和锁摘要校验后，在临时副本补算两份锁的摘要，再用当前代码复核五例。篡改 OpenCV 包中的 wheel 或冻结的判据材料会导致回放中止。自动化回归还覆盖带摘要的最终版 ZIP。
- 扫描本机四个测试数据库及实验归档，六份历史资料包和二十个旧 ZIP 仍引用三个专用镜像。保留镜像与历史归档，新任务使用官方 Python 镜像。旧任务保留原授权和 v1 重演方式。

## 复跑

在仓库根目录使用 Linux x86-64、Docker、Git 和 uv。准备好 Python 3.11 与 3.12 的 slim-bookworm 基础镜像。先按[开发指南](development.md#m2-依赖兼容与编码黄金案例)准备 OpenCV 的 wheel 目录，再在同一终端执行下列命令。准备材料时需要联网。

```bash
set -eu
export PYTHONPATH="$PWD/backend/src:$PWD/backend/tests:$PWD/tests/e2e_cases"
python3 -m pip download --only-binary=:all: --require-hashes --no-deps \
  -r tests/e2e_cases/case_schema_api/wheels.lock -d "$REPROAGENT_WHEELHOUSE"
python3 -m pip download --only-binary=:all: --platform manylinux2014_x86_64 \
  --python-version 3.11 --implementation cp --abi cp311 --abi abi3 \
  -d "$REPROAGENT_WHEELHOUSE" pandas==2.2.3 numpy==1.26.4
out=$(mktemp -d)
run=(uv run --locked --project backend python)
"${run[@]}" tests/e2e_cases/verify_matrix.py "$out/fixtures" --wheelhouse "$REPROAGENT_WHEELHOUSE"
for k in opencv pandas encoding config schema; do
  "${run[@]}" tests/e2e_cases/audit_matrix.py "$k" "$out/fixtures/$k"
done
"${run[@]}" tests/e2e_cases/verify_environment_only.py
REPROAGENT_DOCKER_TESTS=1 REPROAGENT_PACKAGE_TESTS=1 "${run[@]}" -m unittest test_experiments
```

真实模型会消耗额度。使用已配置模型和密钥存储的环境，将 `SETTINGS_DB` 指向该实例的设置数据库。驱动只读取角色配置，输出使用新数据库。验收时不得向模型提供参考补丁或额外检查。

```bash
export REPROAGENT_API_MODE=real
for k in opencv pandas encoding config schema; do
  "${run[@]}" tests/e2e_cases/verify_live.py "$k" "$out/live/$k" --settings-db "$SETTINGS_DB"
  "${run[@]}" tests/e2e_cases/audit_matrix.py "$k" "$out/live/$k"
done
```

[审计程序](../tests/e2e_cases/audit_matrix.py)还会比对随包脚本和工作区版本。对已归档的旧版本，使用对应版本脚本和相同 ID 的基础镜像。重演只需要解压后的材料、Python 3、Git 与 Docker，运行 `python3 replay.py`。
