// User-level Windows checks. Do not edit Docker settings, elevate, or stop other workloads.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;

internal static class Bootstrap {
    static readonly string Wsl = Path.Combine(Environment.SystemDirectory, "wsl.exe");
    const string Install = "请在管理员 PowerShell 运行 wsl --install -d Ubuntu，按提示重启，再打开 Ubuntu 完成用户初始化。";
    const string DesktopHelp = "请安装或打开 Docker Desktop，使用 Linux 容器和 WSL 2 引擎。";

    internal class Result {
        public int Code;
        public string Text, Error;
    }

    // UTF-16 is used by wsl.exe itself. Bash merges its stderr into Linux UTF-8 stdout.
    internal static string Decode(byte[] data) {
        bool wide = data.Length >= 2 && (data[0]==255 && data[1]==254 ||
            data.Where((b,i)=>i%2==1 && b==0).Take(2).Count()==2);
        return (wide ? Encoding.Unicode : Encoding.UTF8).GetString(data).TrimStart('\uFEFF').TrimEnd();
    }

    internal static ProcessStartInfo WslInfo(string args) {
        return Info(Wsl, args);
    }

    static ProcessStartInfo Info(string path, string args) {
        return new ProcessStartInfo(path, args) {
            UseShellExecute=false, CreateNoWindow=true, RedirectStandardOutput=true,
            RedirectStandardError=true, RedirectStandardInput=true
        };
    }

    internal static Result Execute(ProcessStartInfo spec, int seconds, string secret=null) {
        using (var p=Process.Start(spec))
        using (var stdout=new MemoryStream())
        using (var stderr=new MemoryStream()) {
            var output=p.StandardOutput.BaseStream.CopyToAsync(stdout);
            var errors=p.StandardError.BaseStream.CopyToAsync(stderr);
            if (secret!=null) {
                var bytes=Encoding.UTF8.GetBytes(secret+"\n");
                p.StandardInput.BaseStream.Write(bytes,0,bytes.Length);
            }
            p.StandardInput.Close();
            if (!p.WaitForExit(seconds>0 ? seconds*1000 : -1)) {
                try { p.Kill(); } catch (InvalidOperationException) {}
                throw new TimeoutException(Path.GetFileName(spec.FileName)+" 检查超时。请确认 WSL 已初始化、Docker Desktop 已就绪，随后重新检测。");
            }
            Task.WaitAll(output,errors);
            return new Result {Code=p.ExitCode, Text=Decode(stdout.ToArray()), Error=Decode(stderr.ToArray())};
        }
    }

    internal static Dictionary<string,int> ParseList(string text) {
        var versions=new Dictionary<string,int>(StringComparer.OrdinalIgnoreCase);
        foreach (string line in text.Split('\n')) {
            var row=Regex.Match(line,@"^\s*\*?\s*([^\s""*]+)\s{2,}.+?\s+([12])\s*$");
            if (!row.Success) continue;
            string name=row.Groups[1].Value;
            if (!name.StartsWith("docker-desktop",StringComparison.OrdinalIgnoreCase))
                versions[name]=int.Parse(row.Groups[2].Value);
        }
        return versions;
    }

    internal static Dictionary<string,int> Distributions() {
        if (!File.Exists(Wsl)) throw new Exception("未找到 WSL。\r\n"+Install);
        var result=Execute(WslInfo("--list --verbose"),20);
        var versions=ParseList(result.Text);
        if (result.Code!=0 || versions.Count==0)
            throw new Exception("没有检测到可用的 Linux 发行版。\r\n"+Install+
                "\r\n已有 WSL 时请运行 wsl --update 和 wsl --list --verbose 核对状态。");
        return versions;
    }

    internal static void CheckVersion(Dictionary<string,int> versions,string name) {
        if (String.IsNullOrEmpty(name) || !versions.ContainsKey(name))
            throw new Exception("请选择实际安装的 Linux 发行版，然后重新检测。");
        if (versions[name]!=2)
            throw new Exception(name+" 当前使用 WSL 1。请先备份并停止该发行版内的工作，在 PowerShell 运行\r\n"+
                "wsl --set-version "+name+" 2\r\n转换完成后点击「重新检测」。也可选用已有的 WSL 2 发行版。");
    }

    // Only recognize the normal machine and per-user Docker Desktop install locations.
    static string FindDesktop() {
        foreach (var folder in new[]{
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),"Docker","Docker"),
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Programs","DockerDesktop")}) {
            if (File.Exists(Path.Combine(folder,"Docker Desktop.exe"))) return folder;
        }
        return null;
    }

    internal static bool StartDesktop(Action<string> report) {
        string folder=FindDesktop();
        if (folder==null) throw new Exception("在默认安装位置未找到 Docker Desktop。"+DesktopHelp+
            " 如果使用自定义安装目录，请手动启动并重新检测。");
        string cli=Path.Combine(folder,"resources","bin","docker.exe");
        if (File.Exists(cli)) {
            var status=Execute(Info(cli,"desktop status --format json"),10);
            if (status.Code==0 && status.Text.IndexOf("paused",StringComparison.OrdinalIgnoreCase)>=0)
                throw new Exception("Docker Desktop 已暂停。请在 Docker 托盘菜单中选择 Resume，然后重新检测。");
            if (status.Code==0 && Regex.IsMatch(status.Text,"\"Status\"\\s*:\\s*\"running\"",RegexOptions.IgnoreCase)) {
                var modes=Execute(Info(cli,"desktop engine ls"),10);
                if (modes.Code==0 && Regex.IsMatch(modes.Text,@"(?im)^\s*windows\s+\*"))
                    throw new Exception("当前为 Windows 容器模式。请先保存运行中的工作，再从 Docker 托盘菜单选择 Switch to Linux containers。");
                return false;
            }
            if (status.Code==0 && status.Text.IndexOf("starting",StringComparison.OrdinalIgnoreCase)>=0)
                return true;
            if (status.Code==0) {
                report("正在启动 Docker Desktop…");
                var started=Execute(Info(cli,"desktop start --detach"),15);
                if (started.Code==0) return true;
            }
        }
        if (Process.GetProcessesByName("Docker Desktop").Length!=0) return false;
        report("正在启动 Docker Desktop…");
        using (Process.Start(new ProcessStartInfo(Path.Combine(folder,"Docker Desktop.exe")) {
            UseShellExecute=false, CreateNoWindow=true
        })) {}
        return true;
    }

    internal static string EnsureDocker(Func<Result> probe, Func<bool> start, Action<string> report, Action wait) {
        Result result=probe();
        if (result.Code==78) {
            bool starting;
            try { starting=start(); }
            catch (Exception error) { throw new Exception(error.Message+"\r\n"+result.Text); }
            report(starting ? "等待 Docker Desktop 引擎与 WSL 集成就绪…" : "Docker Desktop 已运行，正在复查发行版集成…");
            var elapsed=Stopwatch.StartNew();
            int attempts=starting?30:2;
            for (int i=0; i<attempts && result.Code==78 && elapsed.Elapsed.TotalSeconds<60; ++i) {
                wait();
                result=probe();
            }
            if (result.Code==78 && starting)
                throw new Exception("Docker Desktop 尚未就绪。首次运行时请先在 Docker 窗口完成初始化。\r\n"+result.Text);
        }
        if (result.Code!=0) throw new Exception(result.Text);
        return result.Text;
    }
}
