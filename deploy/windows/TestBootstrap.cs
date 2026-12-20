// Compile alongside Bootstrap.cs with csc /codepage:65001. Uses no real Desktop settings.
using System;
using System.Text;

static class TestBootstrap {
    static void Require(bool condition) {
        if (!condition) throw new Exception("Unexpected installer preflight result");
    }

    static void Failure(Action action,string expected) {
        try { action(); }
        catch (Exception error) { Require(error.Message.Contains(expected));return; }
        throw new Exception("Missing error: "+expected);
    }

    static void Main() {
        string listing="  NAME      STATE           VERSION\r\n* Ubuntu    正在运行        2\r\n"+
            "  Ubuntu-20.04    Stopped    1\r\n  docker-desktop    Running    2\r\n";
        var versions=Bootstrap.ParseList(Bootstrap.Decode(Encoding.Unicode.GetBytes(listing)));
        Require(versions.Count==2);
        Bootstrap.CheckVersion(versions,"Ubuntu");
        Failure(()=>Bootstrap.CheckVersion(versions,"Ubuntu-20.04"),"wsl --set-version Ubuntu-20.04 2");
        Failure(()=>Bootstrap.CheckVersion(versions,"missing"),"请选择");
        string warning="wsl: 检测到 localhost 代理配置，NAT 模式下不可用。";
        Require(Bootstrap.Decode(Encoding.Unicode.GetBytes(warning))==warning);
        string message="Ubuntu · 未检测到 Docker Socket（/var/run/docker.sock）";
        Require(Bootstrap.Decode(Encoding.UTF8.GetBytes(message))==message);

        var offline=new Bootstrap.Result {Code=78,Text=message};
        var ready=new Bootstrap.Result {Code=0,Text="ready"};
        var denied=new Bootstrap.Result {Code=1,Text="无权访问"};
        int tries=0,starts=0;
        Func<bool> start=()=>{starts++;return true;};
        Action<string> log=s=>{};
        Action wait=()=>{};
        Require(Bootstrap.EnsureDocker(()=>ready,start,log,wait)=="ready");
        Failure(()=>Bootstrap.EnsureDocker(()=>denied,start,log,wait),"无权访问");
        Require(starts==0);
        Require(Bootstrap.EnsureDocker(()=>++tries<3?offline:ready,start,log,wait)=="ready");
        Require(starts==1 && tries==3);
        tries=0;
        Failure(()=>Bootstrap.EnsureDocker(()=>{tries++;return offline;},()=>false,log,wait),message);
        Require(tries==3);
        Failure(()=>Bootstrap.EnsureDocker(()=>offline,start,log,wait),"尚未就绪");
        Failure(()=>Bootstrap.EnsureDocker(()=>offline,()=>{throw new Exception("未安装");},log,wait),"未安装");
        Console.WriteLine("PASS WSL version, UTF-8/UTF-16, auto-start, retry, timeout, missing Desktop and permissions");
    }
}
