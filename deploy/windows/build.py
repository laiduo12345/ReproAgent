"""Bundle the host and offline credential bridge using the Windows .NET Framework compiler."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile

HERE = Path(__file__).resolve().parent


def bridge(output, compiler):
    py = Path(sys.base_prefix)
    if sys.version_info[:2] != (3, 12) or sys.platform != "win32" or sys.prefix == sys.base_prefix:
        raise RuntimeError("Use the Windows uv environment with managed Python 3.12")
    helper = output.with_name("ModelProxy.exe")
    subprocess.run([compiler, "/nologo", "/target:exe", "/platform:x64", "/optimize+",
                    f"/out:{helper}", HERE / "ModelProxy.cs"], check=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=4) as z:
        z.write(helper, helper.name)
        for path in py.rglob("*"):
            name = path.relative_to(py)
            if (path.is_file() and name.parts[0] in ("DLLs", "Lib", "python.exe", "python3.dll",
                                                    "python312.dll", "LICENSE.txt", "vcruntime140.dll",
                                                    "vcruntime140_1.dll")
                    and not {"site-packages", "__pycache__", "test", "idlelib", "tkinter"} & set(name.parts)):
                z.write(path, name.as_posix())
        site = Path(sys.prefix) / "Lib/site-packages"
        for path in site.rglob("*"):
            name = path.relative_to(site)
            if (path.is_file() and "__pycache__" not in name.parts and
                    name.parts[0].startswith(("jaraco", "keyring", "platformdirs", "more_itertools",
                                              "win32ctypes", "pywin32_ctypes", "typing_extensions"))):
                z.write(path, "Lib/site-packages/" + name.as_posix())
        for base in ("reproagent", "reproagent/infrastructure", "reproagent/infrastructure/agent"):
            z.writestr(f"Lib/site-packages/{base}/__init__.py", "")
        mod = "reproagent/infrastructure/agent/windows_vault.py"
        z.write(HERE.parents[1] / "backend/src" / mod, "Lib/site-packages/" + mod)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    archive = args.archive.resolve()
    output = args.output.resolve()
    if output.exists():
        raise SystemExit("Select a new output path")
    output.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory() as tmp, archive.open("rb") as f:
        work = Path(tmp)
        compiler = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
        bridge(work / "bridge.zip", compiler)
        shutil.copyfile(HERE / "start.sh", work / "start.sh")
        shutil.copyfile(HERE / "Loopback.cs", work / "Loopback.cs")
        (work / "Bootstrap.cs").write_text((HERE / "Bootstrap.cs").read_text(encoding="utf8"), encoding="utf-8-sig")
        (work / "Host.cs").write_text((HERE / "Host.cs").read_text(encoding="utf8").replace(
            "LINUX_TARBALL_SHA256", hashlib.file_digest(f, "sha256").hexdigest()), encoding="utf-8-sig")
        subprocess.run([compiler, "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                        "/r:System.IO.Compression.FileSystem.dll", "/r:System.Web.Extensions.dll",
                        "/resource:bridge.zip,bridge", f"/resource:{archive},linux",
                        "/resource:start.sh,start", f"/out:{output}", "Host.cs", "Bootstrap.cs", "Loopback.cs"],
                       cwd=work, check=True)
    print(output, output.stat().st_size)
