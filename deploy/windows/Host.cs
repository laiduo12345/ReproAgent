// Build with the in-box .NET Framework compiler. No PowerShell execution policy changes.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

sealed class Host : Form {
    const string Build = "LINUX_TARBALL_SHA256";
    static readonly string Root = Path.Combine(Environment.GetFolderPath(
        Environment.SpecialFolder.LocalApplicationData), "ReproAgentHost");
    static readonly string Folder = Path.Combine(Root, Build);
    static readonly Encoding Utf8 = new UTF8Encoding(false);
    static bool smoke;
    static readonly string CheckId=Guid.NewGuid().ToString("N");
    static string distro;

    sealed class Status {
        public string url {get;set;}
        public bool running {get;set;}
        public bool vault {get;set;}
        public bool models {get;set;}
        public int port {get;set;}
        public string[] remote {get;set;}
        public string data {get;set;}
        public bool auth {get;set;}
        public string web_hash {get;set;}
    }

    static void Extract(string id, string destination) {
        using (var input = Assembly.GetExecutingAssembly().GetManifestResourceStream(id))
        using (var output = File.Create(destination)) input.CopyTo(output);
    }

    static void Prepare() {
        if (File.Exists(Path.Combine(Folder, "complete"))) return;
        Directory.CreateDirectory(Folder);
        Extract("linux", Path.Combine(Folder, "host.tar.gz"));
        Extract("start", Path.Combine(Folder, "start.sh"));
        string zip = Path.Combine(Folder, "bridge.zip");
        Extract("bridge", zip);
        string name = "bridge-" + Guid.NewGuid().ToString("N");
        ZipFile.ExtractToDirectory(zip, Path.Combine(Folder, name));
        File.WriteAllText(Path.Combine(Folder, "complete"), name);
    }

    static readonly HashSet<string> warnings=new HashSet<string>();

    static ProcessStartInfo LinuxCommand(string action, string lan) {
        if (String.IsNullOrEmpty(distro) || distro.Contains("\"") || distro.Any(Char.IsWhiteSpace))
            throw new Exception("请选择名称中不含空白的 WSL 2 发行版");
        var redirect = action == "loopback" ? "" : " 2>&1";
        var spec = Bootstrap.WslInfo("-d " + distro + " --cd ~ --exec /bin/bash -c \"exec bash \\\"$RA_ENTRY\\\"" + redirect + "\"");
        var env = spec.EnvironmentVariables;
        env["RA_ENTRY"] = Path.Combine(Folder, "start.sh");
        env["RA_BUNDLE"] = Path.Combine(Folder, "host.tar.gz");
        env["RA_COMMAND"] = action;
        env["RA_BUILD"] = Build;
        env["RA_LAN"] = lan ?? "";
        env["RA_CHECK"] = smoke ? CheckId : "0";
        env["REPROAGENT_WINDOWS_VAULT_PYTHON"] = Path.Combine(Folder,
            File.ReadAllText(Path.Combine(Folder, "complete")), "python.exe");
        env["WSLENV"] = "RA_ENTRY/p:RA_BUNDLE/p:RA_COMMAND:RA_BUILD:RA_LAN:RA_CHECK:REPROAGENT_WINDOWS_VAULT_PYTHON/p";
        return spec;
    }

    static Bootstrap.Result InvokeLinux(string action, string lan, string secret) {
        var spec=LinuxCommand(action,lan);
        var result=Bootstrap.Execute(spec,action=="preflight" ? 90 : 0,secret);
        foreach (var line in result.Error.Split(new[]{'\r','\n'},StringSplitOptions.RemoveEmptyEntries)) {
            if (line.IndexOf("localhost",StringComparison.OrdinalIgnoreCase)>=0 &&
                    line.IndexOf("NAT",StringComparison.OrdinalIgnoreCase)>=0) {
                // Model traffic uses the Windows user's proxy even in NAT mode.
                continue;
            } else if (result.Code!=0) result.Text+="\r\n"+line;
            else warnings.Add(line);
        }
        if (result.Code!=0 && (String.IsNullOrWhiteSpace(result.Text) || result.Code==127 ||
                result.Text.Contains("Wsl/") || result.Text.Contains("execvpe")))
            result.Text="无法启动 "+distro+"。请先在 PowerShell 运行 wsl -d "+distro+
                " 完成用户初始化，检查 /bin/bash 和 Windows 盘挂载，再点击「重新检测」。\r\n"+result.Text;
        return result;
    }

    static string Command(string action,string lan,string secret) {
        var result=InvokeLinux(action,lan,secret);
        if (result.Code!=0) throw new Exception(result.Text);
        return result.Text;
    }

    static string Warnings() {
        return warnings.Count==0 ? "" : "\r\n\r\n提示（不阻止启动）\r\n"+String.Join("\r\n",warnings);
    }

    static string Preflight(Action<string> report) {
        report("正在检测 "+distro+" 中的 Docker CLI、Socket 和引擎…");
        var text=Bootstrap.EnsureDocker(()=>InvokeLinux("preflight",null,null),
            ()=>Bootstrap.StartDesktop(report),report,()=>Thread.Sleep(2000));
        var info=new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(text);
        return "环境检查通过  ·  "+distro+" / WSL 2\r\nDocker CLI  "+info["cli"]+
            "\r\nSocket  "+info["socket"]+"  ·  引擎可连接\r\n"+
            "CPU "+info["cpu"]+" 核   内存 "+info["memory_MiB"]+" MiB   Docker 可用空间 "+info["docker_MiB"]+" MiB";
    }

    static Status ReadStatus() {
        return new JavaScriptSerializer().Deserialize<Status>(Command("status",null,null).Trim());
    }

    static string Digest(byte[] bytes) {
        using (var sha=SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-","").ToLowerInvariant();
    }

    static Loopback localRelay;

    static Loopback NewLoopback(int port, int destination) {
        var spec=LinuxCommand("loopback",null);
        spec.EnvironmentVariables["RA_PORT"]=destination.ToString();
        spec.EnvironmentVariables["WSLENV"]+=":RA_PORT";
        return new Loopback(port,()=>spec);
    }

    static void CloseLocal() {
        var old=Interlocked.Exchange(ref localRelay,null);
        if (old!=null) old.Dispose();
    }

    static void EnsureWeb(Status current) {
        if (!current.running) { CloseLocal(); return; }
        if (localRelay!=null && localRelay.Port!=current.port) CloseLocal();
        try { CheckWeb(current); }
        catch (WebException e) {
            if (e.Status!=WebExceptionStatus.ConnectFailure || localRelay!=null) throw;
            localRelay=NewLoopback(current.port,current.port);
            try { CheckWeb(current); }
            catch { CloseLocal(); throw; }
        }
    }

    static void CheckWeb(Status current, int testPort=0) {
        string local="http://127.0.0.1:"+current.port;
        if (current.url!=local) throw new Exception("工作台地址不一致");
        if (testPort!=0) local="http://127.0.0.1:"+testPort;
        var req=(HttpWebRequest)WebRequest.Create(local+"/");
        if (testPort!=0) req.Host=new Uri(current.url).Authority;
        req.Proxy=null; req.AllowAutoRedirect=false; req.Timeout=5000; req.ReadWriteTimeout=5000;
        req.KeepAlive=false;
        using (var response=req.GetResponse())
        using (var data=new MemoryStream()) {
            response.GetResponseStream().CopyTo(data);
            if (Digest(data.ToArray())!=current.web_hash)
                throw new Exception("Windows 本机端口被占用，或 WSL 转发没有连接到当前工作台。");
        }
        if (!current.auth) return;
        var session=(HttpWebRequest)WebRequest.Create(local+"/api/session");
        if (testPort!=0) session.Host=new Uri(current.url).Authority;
        session.Proxy=null; session.AllowAutoRedirect=false; session.Timeout=5000; session.KeepAlive=false;
        try { using (session.GetResponse()) throw new Exception("工作台未要求登录，已停止转发。"); }
        catch (WebException e) {
            using (var response=e.Response as HttpWebResponse) {
                if (response==null || response.StatusCode!=HttpStatusCode.Unauthorized) throw;
            }
        }
    }

    // Bind only the selected LAN interface. WSL verifies origins and sessions.
    TcpListener relay;
    readonly HashSet<TcpClient> clients = new HashSet<TcpClient>();
    async void Forward(TcpClient client, Status current) {
        clients.Add(client);
        try {
            using (client) using (var peer = new TcpClient()) {
                // Fail closed if WSL shut down or the selected service changed.
                if (!current.auth) return;
                await Task.Run(()=>CheckWeb(current));
                await peer.ConnectAsync(IPAddress.Loopback, current.port);
                var upstream = client.GetStream().CopyToAsync(peer.GetStream());
                var downstream = peer.GetStream().CopyToAsync(client.GetStream());
                await Task.WhenAny(upstream, downstream);
            }
        } catch (Exception ex) { Trace.WriteLine(ex.GetType().Name); }
        finally { clients.Remove(client); }
    }
    async void Serve(TcpListener listener, Status current) {
        try {
            while (relay == listener) {
                TcpClient c = await listener.AcceptTcpClientAsync();
                if (clients.Count >= 128 || relay != listener) c.Close();
                else Forward(c, current);
            }
        } catch (Exception ex) {
            if (relay == listener) output.Text = "局域网连接已停止  " + ex.Message;
        }
    }
    void CloseRelay() {
        var old = relay;
        relay = null;
        if (old != null) old.Stop();
        foreach (var c in clients.ToArray()) c.Close();
    }

    readonly ComboBox distros = new ComboBox {DropDownStyle=ComboBoxStyle.DropDownList, Width=202};
    readonly TextBox output = new TextBox {Multiline=true, ReadOnly=true, ScrollBars=ScrollBars.Vertical,
        BorderStyle=BorderStyle.FixedSingle, BackColor=Color.White, Dock=DockStyle.Fill};
    readonly FlowLayoutPanel buttons = new FlowLayoutPanel {Dock=DockStyle.Top,AutoSize=true,AutoSizeMode=AutoSizeMode.GrowAndShrink,Padding=new Padding(0,0,0,12)};
    readonly NotifyIcon tray = new NotifyIcon {Text="ReproAgent 实验主机",Icon=SystemIcons.Application};
    Status status;
    bool exiting;

    void Button(string label, Action click) {
        var button = new Button {Text=label, AutoSize=true,Height=34, FlatStyle=FlatStyle.System};
        button.Click += (s,e)=>click();
        buttons.Controls.Add(button);
    }

    void OpenWeb() {
        if (status!=null && status.running) Process.Start(status.url);
    }

    async void RefreshHosts(bool initial) {
        buttons.Enabled=false;
        output.Text="正在检查 WSL 发行版和版本…";
        string selected=distros.SelectedItem as string;
        try {
            var versions=await Task.Run(()=>Bootstrap.Distributions());
            var choice=Path.Combine(Root,"distro.txt");
            if (selected==null && File.Exists(choice)) selected=File.ReadAllText(choice);
            var names=versions.Keys.ToArray();
            distros.Items.Clear();
            distros.Items.AddRange(names);
            if (selected!=null && versions.ContainsKey(selected)) distros.SelectedItem=selected;
            else if (selected!=null) {
                output.Text="未找到上次使用的 "+selected+"。请检查 wsl --list --verbose，恢复原发行版后重新检测。选择其他发行版会使用独立的数据目录。";
                distros.Enabled=true;
                return;
            } else if (names.Length==1) distros.SelectedIndex=0;
            else if (versions.Count(x=>x.Value==2)==1) distros.SelectedItem=versions.First(x=>x.Value==2).Key;
            if (distros.SelectedIndex<0) {
                output.Text="请选择主机使用的 WSL 2 发行版，点击「重新检测」或「启动」。\r\n\r\n"+
                    String.Join("\r\n",versions.Select(x=>x.Key+"  ·  WSL "+x.Value));
                return;
            }
        } catch (Exception error) {
            output.Text=error.Message+"\r\n完成后点击「重新检测」。";
            return;
        } finally {buttons.Enabled=true;}
        Run(initial?"up":"preflight");
    }

    void Progress(string message) {
        if (!IsDisposed && IsHandleCreated)
            BeginInvoke(new Action(()=>output.Text=message));
    }

    async void Run(string command, string lan=null, string password=null) {
        if (distros.SelectedItem == null) {output.Text="请先选择 Linux 发行版。";return;}
        distro=distros.SelectedItem.ToString();
        buttons.Enabled=false;
        warnings.Clear();
        output.Text="正在检查 "+distro+" 及安装文件…";
        string checks="";
        try {
            if (command=="disable" || command=="stop" || command=="uninstall") CloseRelay();
            string log = await Task.Run(()=> {
                Bootstrap.CheckVersion(Bootstrap.Distributions(),distro);
                Prepare();
                if (command=="preflight" || command=="doctor" || command=="up" || command=="restart") {
                    checks=Preflight(Progress);
                    if (command=="preflight") return checks+"\r\n\r\n可点击「启动」打开工作台。";
                    Progress(checks+"\r\n\r\n正在执行操作。首次启动将导入基础镜像，请稍候…");
                }
                string result=Command(command,lan,password);
                var current=ReadStatus();
                EnsureWeb(current);
                status=current;
                return result;
            });
            if (command=="preflight") {output.Text=log+Warnings();return;}
            distros.Enabled=!status.running;
            output.Text=log.Replace("\r\n","\n").Replace("\n","\r\n");
            if (status.running) {
                File.WriteAllText(Path.Combine(Root,"distro.txt"),distro);
                output.Text = "工作台  " + status.url + "\r\n" +
                    (status.models?"已选择模型":"请在工作台设置中选择研究与执行模型") +
                    (status.vault?"":"\r\nWindows 凭据桥不可用，请检查 WSL 互操作。") +
                    "\r\n\r\n" + (command=="logs" || command=="doctor" ? output.Text : checks);
                if (command=="up" || command=="restart" || command=="enable" || command=="disable") {
                    CloseRelay();
                    if (status.auth && status.remote.Length>0) {
                        var address=IPAddress.Parse(new Uri(status.remote[0]).Host);
                        relay=new TcpListener(address,status.port);
                        relay.Start(); Serve(relay,status);
                    }
                }
                if (status.remote.Length>0) output.AppendText("\r\n局域网  "+status.remote[0] +
                    "\r\nHTTP 仅用于可信局域网。请按需允许当前端口通过专用网络防火墙。");
                if (command=="up" || command=="enable") OpenWeb();
            }
            output.AppendText(Warnings());
            output.SelectionStart=0;output.ScrollToCaret();
        } catch(Exception ex) {
            if (command=="up" || command=="enable" || command=="restart") CloseRelay();
            output.Text=distro+"  ·  操作未完成\r\n\r\n"+ex.Message.Replace("\r\n","\n").Replace("\n","\r\n")+Warnings();
        } finally {buttons.Enabled=true;}
    }

    void Configure() {
        if (status==null || !status.running) return;
        using (var form=new Form {Text="多端访问 · 可信局域网 HTTP",ClientSize=new Size(485,275),
                Font=Font,StartPosition=FormStartPosition.CenterParent,FormBorderStyle=FormBorderStyle.FixedDialog}) {
            var list=new ComboBox {Left=20,Top=50,Width=435,DropDownStyle=ComboBoxStyle.DropDownList};
            list.Items.Add("仅本机，启用密码登录");
            // Prefer the active LAN over host-only WSL and Docker adapters.
            var networks=NetworkInterface.GetAllNetworkInterfaces()
                .Where(n=>n.OperationalStatus==OperationalStatus.Up)
                .Select(n=>n.GetIPProperties())
                .OrderByDescending(n=>n.GatewayAddresses.Any(g=>g.Address.AddressFamily==AddressFamily.InterNetwork));
            foreach (var addr in networks.SelectMany(n=>n.UnicastAddresses).Select(ip=>ip.Address).Distinct()) {
                var b=addr.GetAddressBytes();
                if (b.Length==4 && (b[0]==10 || b[0]==192 && b[1]==168 || b[0]==172 && b[1]>=16 && b[1]<=31))
                    list.Items.Add(addr.ToString());
            }
            list.SelectedIndex=list.Items.Count>1 ? 1 : 0;
            if (status.remote.Length>0) {
                var active=new Uri(status.remote[0]).Host;
                list.SelectedIndex=list.Items.Contains(active) ? list.Items.IndexOf(active) : 0;
            }
            bool fresh=!status.auth;
            var a=new TextBox {Left=20,Top=121,Width=435,UseSystemPasswordChar=true,Visible=fresh};
            var b2=new TextBox {Left=20,Top=156,Width=435,UseSystemPasswordChar=true,Visible=fresh};
            var ok=new Button {Left=322,Top=214,Width=134,Height=35,Text="确认并重启",DialogResult=DialogResult.OK};
            form.Controls.AddRange(new Control[]{list,a,b2,ok,
                new Label {Left=20,Top=14,AutoSize=true,Text="选择监听地址，端口 "+status.port+"。登录者可管理所有设置。"},
                new Label {Left=20,Top=90,AutoSize=true,Text=fresh?"输入并确认实例密码（12 至 256 字符）":"沿用现有密码。HTTP 不加密，请仅在可信局域网使用。"}});
            if (form.ShowDialog(this)!=DialogResult.OK) return;
            if (fresh && (a.Text!=b2.Text || a.Text.Length<12 || a.Text.Length>256)) {
                MessageBox.Show("密码不符合要求或输入不一致。");return;
            }
            if (list.SelectedIndex>0 && !status.remote.Contains("http://"+list.Text+":"+status.port)) {
                var probe=new TcpListener(IPAddress.Parse(list.Text),status.port);
                try { probe.Start(); }
                catch (SocketException) { MessageBox.Show("该地址或端口不可用，请选择其他网卡。");return; }
                finally { probe.Stop(); }
            }
            Run("enable",list.SelectedIndex==0?"":list.Text,fresh?a.Text:null);
        }
    }

    Host() {
        Text="ReproAgent  ·  实验主机"; Font=new Font("Microsoft YaHei UI",10);
        ClientSize=new Size(810,460); MinimumSize=new Size(740,410);
        Padding=new Padding(16); StartPosition=FormStartPosition.CenterScreen;
        Controls.Add(output); Controls.Add(buttons); buttons.Controls.Add(distros);
        Button("启动",()=>Run("up")); Button("重新检测",()=>RefreshHosts(false)); Button("打开工作台",OpenWeb);
        Button("诊断",()=>Run("doctor")); Button("日志",()=>Run("logs"));
        Button("停止",()=>Run("stop")); Button("重启",()=>Run("restart"));
        Button("多端访问",Configure); Button("关闭局域网",()=>Run("disable"));
        Button("数据目录",()=>{if(status!=null && status.data!=null) Process.Start("explorer.exe",
            "\"\\\\wsl.localhost\\"+distro+status.data.Replace('/','\\')+"\"");});
        Button("卸载主机程序",()=>{if(MessageBox.Show("停止并移除已安装的 Linux 程序？将保留数据、配置和备份。",
            Text,MessageBoxButtons.OKCancel)==DialogResult.OK) Run("uninstall");});
        var menu=new ContextMenuStrip();
        menu.Items.Add("显示主机",null,(s,e)=>{Show();Activate();});
        menu.Items.Add("退出管理器",null,(s,e)=>{exiting=true;Close();});
        tray.ContextMenuStrip=menu; tray.Visible=true;
        tray.DoubleClick+=(s,e)=>{Show();Activate();};
        FormClosing+=(s,e)=>{
            if (!exiting && e.CloseReason==CloseReason.UserClosing && status!=null && status.running) {
                e.Cancel=true; Hide(); return;
            }
            CloseLocal(); CloseRelay(); tray.Dispose();
        };
        Shown+=(s,e)=>RefreshHosts(true);
    }

    [STAThread]
    static int Main(string[] args) {
        ServicePointManager.SecurityProtocol=SecurityProtocolType.Tls12;
        if (args.Length==3 && (args[0]=="--check" || args[0]=="--preflight")) {
            smoke=true; distro=args[1];
            bool attempted=false;
            try {
                Bootstrap.CheckVersion(Bootstrap.Distributions(),distro);
                Prepare();
                var lines=Preflight(s=>{})+"\r\n";
                if (args[0]=="--preflight") {
                    File.WriteAllText(args[2],lines+Warnings(),Utf8);
                    return 0;
                }
                attempted=true;
                lines+=Command("up",null,null);
                var result=ReadStatus();
                EnsureWeb(result);
                using (var fallback=NewLoopback(0,result.port)) CheckWeb(result,fallback.Port);
                lines+=Command("doctor",null,null);
                using (var client=new WebClient()) {
                    client.Proxy=null;
                    if (client.DownloadString(result.url+"/api/tasks").Trim()!="[]") throw new Exception("unexpected tasks");
                }
                Command("enable",null,Guid.NewGuid().ToString("N"));
                var secured=ReadStatus();
                if (!secured.auth || secured.remote.Length!=0 || !secured.url.StartsWith("http://"))
                    throw new Exception("本机 HTTP 登录范围错误");
                EnsureWeb(secured);
                using (var fallback=NewLoopback(0,secured.port)) CheckWeb(secured,fallback.Port);
                lines+="\nPASS Windows loopback, WSL fallback, Web digest, vault and HTTP password login\n";
                File.WriteAllText(args[2],lines+Warnings(),Utf8);
                return result.running && result.vault && secured.running && secured.vault ? 0 : 2;
            } catch (Exception e) {File.WriteAllText(args[2],e.Message+Warnings(),Utf8);return 1;}
            finally { CloseLocal(); if (attempted) try {Command("stop",null,null);} catch(Exception) {} }
        }
        Application.EnableVisualStyles();
        bool first;
        using (var signal=new EventWaitHandle(false,EventResetMode.AutoReset,
                @"Local\ReproAgentHost-"+Build,out first)) {
            if (!first) { signal.Set(); return 0; }
            var form=new Host();
            var timer=new System.Windows.Forms.Timer {Interval=500};
            timer.Tick+=(s,e)=>{
                if (!signal.WaitOne(0)) return;
                form.Show(); form.Activate();
                if (form.buttons.Enabled) form.Run("up");
            };
            timer.Start();
            Application.Run(form);
            timer.Dispose();
        }
        return 0;
    }
}
