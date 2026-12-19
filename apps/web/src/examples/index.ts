import pandas from "./pandas.py?raw";
import sample from "./sample.csv?raw";
import opencv from "./opencv.py?raw";
import requirements from "./requirements.txt?raw";
import config from "./config.py?raw";
import bom from "./bom.py?raw";

export type StarterPrompt = {
  tag: string;
  label: string;
  prompt: string;
  inputs: Record<string, string>;
};

export const starterPrompts: StarterPrompt[] = [
  {
    tag: "数据处理",
    inputs: { "reproduce.py": pandas, "sample.csv": sample },
    label: "CSV 里有空编号时导入失败",
    prompt: [
      "我每天都要把一份 CSV 导进系统。以前每行都有编号，这两天有人把几条记录的 id 留空了，导入脚本就报错了，整批数据都进不去。",
      "这些空着的编号后面会再补，不能把整行删掉，也不能直接填 0，因为 0 本身就是一个有效编号。下游用的是 pandas 的可空整数列，其他编号和行顺序也得保留。",
      "我把脚本和一小份样本附上了。线上用的是 Python 3.11、pandas 2.2.3 和 NumPy 1.26.4，暂时不能换版本。帮我看看能不能只改 load_ids，跑一下样本，再换一份有负数、0 和空值的数据试试。",
    ].join("\n\n"),
  },
  {
    tag: "依赖冲突",
    inputs: { "reproduce.py": opencv, "requirements.txt": requirements },
    label: "升级 NumPy 后无法导入 OpenCV",
    prompt: [
      "我有个用 Python 和 OpenCV 写的图像处理程序，之前一直运行得好好的。最近因为其他功能需要，升级了一下 NumPy，结果现在程序启动的时候就报错了，好像是 cv2 导入失败。",
      "我用的是 Python 3.11，目前项目里还有其他地方依赖现在的 OpenCV 版本，所以这两个版本最好都不要动。",
      "我把能复现问题的代码和依赖文件发给你了，帮我看看是什么原因，尽量用最小的改动解决，并且实际跑一下，确认修复之后图像处理的结果也是正确的。",
    ].join("\n\n"),
  },
  {
    tag: "配置排错",
    inputs: { "reproduce.py": config, ".env": "PORT=9100\n", "config.yaml": "port: 8200\n" },
    label: ".env 里改了端口却没生效",
    prompt: [
      "我在本地把服务端口写进了 .env，明明填的是 9100，启动时却还是用 8000。项目里还有一份大家共用的 config.yaml，里面写的是 8200。我检查过了，这次启动前没有单独设置 PORT。",
      "我们部署时会直接传 PORT，这个值应该优先。平时在自己电脑上用 .env，没配的时候才用公共配置，都没填才用 8000。",
      "我把读取配置的代码和两个配置文件都附上了。环境是 Python 3.11，机器不能联网，也装不了新包。麻烦只改 load_port，保留原来的调用方式和断言，实际试一下这几种情况，不用启动服务。",
    ].join("\n\n"),
  },
  {
    tag: "编码异常",
    inputs: { "reproduce.py": bom, "orders.csv": "\uFEFFid,city\r\n101,北京\r\n102,上海\r\n" },
    label: "Windows 导出的 CSV 找不到 id 列",
    prompt: [
      "同事在 Windows 上导出了一份订单 CSV，我拿到 Linux 上用 Python 读取，程序却说找不到 id。表格打开后第一列明明就是 id，我自己之前做的那份 CSV 也一直能读。",
      "这两种文件以后都会收到，不能每次都让同事重新导出。编号 0 是有效的，中文城市名和订单顺序也不能变。我们用的是 Python 3.11，运行环境离线，只能用标准库。",
      "我把出问题的文件和脚本附上了。能帮我查一下，只改 load_rows，保留接口和原始文件吗？修好后麻烦跑一下附件，再拿一份普通的 UTF-8 文件试试。",
    ].join("\n\n"),
  },
];
