"""Public inputs and review limits only. No expected patches or private checks."""

from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parent
COMMAND = "python -I -B reproduce.py"
PYPI = {"pypi.org", "files.pythonhosted.org"}
BUDGET = dict(max_search_rounds=8, max_iterations=24, max_execution_ms=900000,
              sandbox_ttl_ms=900000, max_tokens=800000, max_cost_usd_micros=None)


@dataclass(frozen=True)
class Scenario:
    folder: str
    data: str
    image: str
    observed: str
    expected: str
    source: str = "reproduce.py"
    dependency: str = ""
    python: str = "3.11"

    def goal(self):
        return dict(
            goal="复现并修复附件程序的故障，保持已有函数签名和入口，独立验证业务要求。",
            observed_behavior=self.observed, expected_behavior=self.expected,
            environment=[dict(name="python", value=self.python), dict(name="base_image", value=self.image),
                         dict(name="network", value="仅准备阶段允许 PyPI" if self.dependency else "offline")],
            constraints=[f"只允许修改 {self.source}，不得修改或删除原有断言、测试和输入数据。",
                         "仅给出一个可执行候选。依赖版本固定，使用现成镜像中匹配的环境。"
                         + (f"环境必须安装 {self.dependency}，申请 pypi.org 和 files.pythonhosted.org，"
                            "不允许改用其他版本。" if self.dependency else "准备阶段也不联网。")],
            reproduction_steps=[COMMAND], acceptance_criteria=[self.expected],
            budget=BUDGET, research_mode="auto_discover",
        )


CASES = {
    "pandas": Scenario("case_pandas_csv_dtype", "sample.csv", "reproagent-demo-pandas:2.2.3",
                       "pandas 2.2.3 和 NumPy 1.26.4 下 CSV 的 id 列被读成 float64，引发断言失败。",
                       "保持 pandas 2.2.3，load_csv 返回的 id 列必须是 Int64。保留缺失位置、所有整数精度和其他列。"),
    "opencv": Scenario("case_numpy_opencv_compat", "requirements.txt", "reproagent-golden-opencv:1",
                       "NumPy 2.0.0 与 opencv-python-headless 4.9.0.80 下导入 cv2 时 multiarray failed to import。",
                       "保留 OpenCV 4.9.0.80，成功导入并按原代码得到正确的 BGR 转灰度像素结果。"
                       "程序依照 requirements.txt 从 /opt/packages 选择预装的独立版本。",
                       source="requirements.txt"),
    "encoding": Scenario("case_encoding_or_config", "cities.csv", "python:3.11-slim-bookworm",
                         "城市销售表来自 GBK 导出，read_sales 解码时报 UnicodeDecodeError。",
                         "按原顺序读取 GBK 文件中的所有城市名称和整数金额，不改变输入文件。"),
    "config": Scenario("case_config_priority", "settings.ini", "python:3.12-slim-bookworm",
                       "显式传入重试次数 0 仍返回配置中的 6，出现 ValueError。",
                       "retries 优先采用显式指定的非负整数（含 0），未指定时采用配置中的整数，再缺失时默认为 3。",
                       python="3.12"),
    "schema": Scenario("case_schema_api", "order.json", "python:3.12-slim-bookworm",
                       "在 marshmallow 3.26.1 下读取订单数量出现 dict 没有 data 属性的 AttributeError。",
                       "quantity 使用原来的 Order 模式返回整型数量，缺失或非法数量仍抛出 ValidationError。",
                       dependency="marshmallow==3.26.1", python="3.12"),
}
