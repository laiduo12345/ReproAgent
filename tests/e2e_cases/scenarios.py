"""Public inputs and review limits only. No expected patches or private checks."""

from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parent
COMMAND = "python -I -B reproduce.py"
PYPI = {"pypi.org", "files.pythonhosted.org"}
BUDGET = dict(max_record_bytes=1024**3, max_search_rounds=8, max_iterations=24, max_execution_ms=900000,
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

    @property
    def pins(self):
        return self.dependency.split()

    @property
    def fixed(self):
        return self.pins[1:] if self.data == "requirements.txt" else self.pins

    def goal(self):
        return dict(
            goal="复现并修复附件程序的故障，保持已有函数签名和入口，独立验证业务要求。",
            observed_behavior=self.observed, expected_behavior=self.expected,
            environment=[dict(name="python", value=self.python),
                         dict(name="network", value="允许在实验容器内通过 PyPI 安装预编译 wheel" if self.dependency else "offline")],
            constraints=[f"只允许修改 {self.source}，不得修改或删除原有断言、测试和输入数据。",
                         "只给一个候选。保留当前 Python 版本。"
                         + ("只允许调整 NumPy 版本，修改 requirements.txt，保留 OpenCV 原版本。" if self.data == "requirements.txt"
                            else f"保持依赖版本 {self.dependency} 不变。" if self.dependency else "仅使用标准库，全程离线。")],
            reproduction_steps=[COMMAND], acceptance_criteria=[self.expected],
            budget=BUDGET, research_mode="auto_discover",
        )


CASES = {
    "pandas": Scenario("case_pandas_csv_dtype", "sample.csv", "python:3.11-slim-bookworm",
                       "pandas 2.2.3 和 NumPy 1.26.4 下 CSV 的 id 列被读成 float64，引发断言失败。",
                       "保持 pandas 2.2.3，load_csv 返回的 id 列必须是 Int64。保留缺失位置、所有整数精度和其他列。",
                       dependency="pandas==2.2.3 numpy==1.26.4"),
    "opencv": Scenario("case_numpy_opencv_compat", "requirements.txt", "python:3.11-slim-bookworm",
                       "升级 NumPy 到 2.1.0 后，我的图片处理程序一启动就在 import cv2 时报错，提示 numpy.core.multiarray failed to import。",
                       "还得用原来的 OpenCV 4.9.0.80，希望脚本能正常启动，灰度值和之前一样是 [[0,29],[150,76]]。",
                       source="requirements.txt", dependency="numpy==2.1.0 opencv-python-headless==4.9.0.80"),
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
