// Build with the in-box .NET Framework compiler. No PowerShell execution policy changes.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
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
    static readonly string Wsl = Path.Combine(Environment.SystemDirectory, "wsl.exe");
    static readonly string Cert = Path.Combine(Folder, "ReproAgent-root.crt");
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
        public string certificate {get;set;}
        public string tls_hash {get;set;}
        public string ca_hash {get;set;}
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

    static ProcessStartInfo WslInfo(string args) {
        return new ProcessStartInfo(Wsl, args) {
            UseShellExecute=false, CreateNoWindow=true, RedirectStandardOutput=true,
            RedirectStandardError=true, RedirectStandardInput=true, StandardOutputEncoding=Utf8
        };
    }

    static string[] Distributions() {
        var spec = WslInfo("--list --quiet");
        spec.StandardOutputEncoding = Encoding.Unicode;
        using (var p = Process.Start(spec)) {
            string text = p.StandardOutput.ReadToEnd();
            p.WaitForExit();
            if (p.ExitCode != 0) throw new Exception("请安装 WSL 2，并准备可用的 Linux 发行版。");
            return text.Split('\n').Select(x=>x.Trim().Trim('\0')).Where(x=>x.Length>0 &&
                !x.StartsWith("docker-desktop") && !x.Contains("\"")).ToArray();
        }
    }

    static string Command(string action, string lan, string secret) {
        if (String.IsNullOrEmpty(distro) || distro.Contains("\"") || distro.Any(Char.IsWhiteSpace))
            throw new Exception("请选择名称中不含空白的 WSL 2 发行版");
        var spec = WslInfo("-d " + distro + " --cd ~ --exec /bin/bash -c \"exec bash \\\"$RA_ENTRY\\\"\"");
        var env = spec.EnvironmentVariables;
        env["RA_ENTRY"] = Path.Combine(Folder, "start.sh");
        env["RA_BUNDLE"] = Path.Combine(Folder, "host.tar.gz");
        env["RA_CERT"] = Cert;
        env["RA_COMMAND"] = action;
        env["RA_BUILD"] = Build;
        env["RA_LAN"] = lan ?? "";
        env["RA_CHECK"] = smoke ? CheckId : "0";
        env["REPROAGENT_WINDOWS_VAULT_PYTHON"] = Path.Combine(Folder,
            File.ReadAllText(Path.Combine(Folder, "complete")), "python.exe");
        env["WSLENV"] = "RA_ENTRY/p:RA_BUNDLE/p:RA_CERT/p:RA_COMMAND:RA_BUILD:RA_LAN:RA_CHECK:REPROAGENT_WINDOWS_VAULT_PYTHON/p";
        using (var p = Process.Start(spec)) {
            var output = p.StandardOutput.ReadToEndAsync();
            var errors = p.StandardError.ReadToEndAsync();
            if (secret != null) {
                var bytes = Utf8.GetBytes(secret + "\n");
                p.StandardInput.BaseStream.Write(bytes,0,bytes.Length);
            }
            p.StandardInput.Close();
            p.WaitForExit();
            if (p.ExitCode != 0) throw new Exception(output.Result + "\n" + errors.Result.Replace("\0",""));
            return output.Result;
        }
    }

    static Status ReadStatus() {
        return new JavaScriptSerializer().Deserialize<Status>(Command("status",null,null).Trim());
    }

    static string Digest(byte[] bytes) {
        using (var sha=SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-","").ToLowerInvariant();
    }

    static void CheckWeb(Status current) {
        bool tls=!String.IsNullOrEmpty(current.certificate);
        string local=(tls?"https":"http")+"://127.0.0.1:"+current.port;
        if (current.url!=local) throw new Exception("工作台地址不一致");
        var req=(HttpWebRequest)WebRequest.Create(local+"/");
        req.Proxy=null; req.AllowAutoRedirect=false; req.Timeout=5000; req.ReadWriteTimeout=5000;
        req.KeepAlive=false;
        if (tls) req.ServerCertificateValidationCallback=(s,cert,chain,errors)=>
            cert!=null && Digest(cert.GetRawCertData())==current.tls_hash;
        using (var response=req.GetResponse())
        using (var data=new MemoryStream()) {
            response.GetResponseStream().CopyTo(data);
            if (Digest(data.ToArray())!=current.web_hash)
                throw new Exception("Windows 本机端口被占用，或 WSL 转发没有连接到当前工作台。");
        }
    }

    // Forward only encrypted traffic from the selected Windows LAN address.
    // The WSL service itself verifies HTTPS origins, sessions and permissions.
    TcpListener relay;
    readonly HashSet<TcpClient> clients = new HashSet<TcpClient>();
    async void Forward(TcpClient client, Status current) {
        clients.Add(client);
        try {
            using (client) using (var peer = new TcpClient()) {
                // Fail closed if WSL shut down or the selected service changed.
                if (String.IsNullOrEmpty(current.tls_hash)) return;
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
    readonly FlowLayoutPanel buttons = new FlowLayoutPanel {Dock=DockStyle.Top,Height=112};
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

    async void Run(string command, string lan=null, string password=null) {
        if (distros.SelectedItem == null) {output.Text="请先选择 Linux 发行版。";return;}
        distro=distros.SelectedItem.ToString();
        buttons.Enabled=false;
        output.Text="正在检查 WSL、安装文件和服务状态。首次启动将导入基础镜像，请稍候…";
        try {
            if (command=="disable" || command=="stop" || command=="uninstall") CloseRelay();
            string log = await Task.Run(()=> {
                Prepare();
                string result=Command(command,lan,password);
                var current=ReadStatus();
                if (current.running) CheckWeb(current);
                status=current;
                return result;
            });
            distros.Enabled=!status.running;
            output.Text=log.Replace("\n","\r\n");
            if (status.running) {
                File.WriteAllText(Path.Combine(Root,"distro.txt"),distro);
                output.Text = "工作台  " + status.url + "\r\n" +
                    (status.models?"已选择模型":"请在工作台设置中选择研究与执行模型") +
                    (status.vault?"":"\r\nWindows 凭据桥不可用，请检查 WSL 互操作。") +
                    "\r\n\r\n" + (command=="logs" || command=="doctor" ? output.Text : "");
                if (command=="up" || command=="restart" || command=="enable" || command=="disable") {
                    CloseRelay();
                    if (status.remote.Length>0) {
                        var address=IPAddress.Parse(new Uri(status.remote[0]).Host);
                        relay=new TcpListener(address,status.port);
                        relay.Start(); Serve(relay,status);
                    }
                }
                if (status.remote.Length>0) output.AppendText("\r\n局域网  "+status.remote[0] +
                    "\r\n请在自己的设备上核对证书，并按需要允许当前端口通过专用网络防火墙。");
                if (status.certificate.Length>0) output.AppendText("\r\n公开根证书  "+Cert+
                    "\r\nSHA-256  "+status.ca_hash);
                if (command=="up" && status.certificate.Length==0) OpenWeb();
            }
        } catch(Exception ex) {
            if (command=="up" || command=="enable" || command=="restart") CloseRelay();
            output.Text="操作未完成。请检查 WSL 2、Docker Desktop 和所选发行版的集成设置。\r\n"+ex.Message;
        } finally {buttons.Enabled=true;}
    }

    void Configure() {
        if (status==null || !status.running) return;
        using (var form=new Form {Text="启用 HTTPS",ClientSize=new Size(485,275),
                Font=Font,StartPosition=FormStartPosition.CenterParent,FormBorderStyle=FormBorderStyle.FixedDialog}) {
            var list=new ComboBox {Left=20,Top=50,Width=435,DropDownStyle=ComboBoxStyle.DropDownList};
            list.Items.Add("仅本机 HTTPS");
            foreach (var addr in Dns.GetHostAddresses(Dns.GetHostName())) {
                var b=addr.GetAddressBytes();
                if (b.Length==4 && (b[0]==10 || b[0]==192 && b[1]==168 || b[0]==172 && b[1]>=16 && b[1]<=31))
                    list.Items.Add(addr.ToString());
            }
            list.SelectedIndex=0;
            bool fresh=status.certificate.Length==0;
            var a=new TextBox {Left=20,Top=121,Width=435,UseSystemPasswordChar=true,Visible=fresh};
            var b2=new TextBox {Left=20,Top=156,Width=435,UseSystemPasswordChar=true,Visible=fresh};
            var ok=new Button {Left=322,Top=214,Width=134,Height=35,Text="确认并重启",DialogResult=DialogResult.OK};
            form.Controls.AddRange(new Control[]{list,a,b2,ok,
                new Label {Left=20,Top=14,AutoSize=true,Text="选择监听地址，端口 "+status.port+"。登录者可管理所有设置。"},
                new Label {Left=20,Top=90,AutoSize=true,Text=fresh?"输入并确认实例密码（12 至 256 字符）":"沿用现有密码。请在每台使用设备上信任根证书。"}});
            if (form.ShowDialog(this)!=DialogResult.OK) return;
            if (fresh && (a.Text!=b2.Text || a.Text.Length<12 || a.Text.Length>256)) {
                MessageBox.Show("密码不符合要求或输入不一致。");return;
            }
            if (list.SelectedIndex>0 && !status.remote.Contains("https://"+list.Text+":"+status.port)) {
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
        ClientSize=new Size(750,400); MinimumSize=new Size(740,410);
        Padding=new Padding(16); StartPosition=FormStartPosition.CenterScreen;
        Controls.Add(output); Controls.Add(buttons); buttons.Controls.Add(distros);
        Button("启动",()=>Run("up")); Button("打开工作台",OpenWeb);
        Button("诊断",()=>Run("doctor")); Button("日志",()=>Run("logs"));
        Button("停止",()=>Run("stop")); Button("重启",()=>Run("restart"));
        Button("多端访问",Configure); Button("关闭局域网",()=>Run("disable"));
        Button("查看证书",()=>{if(File.Exists(Cert)) Process.Start("explorer.exe","/select,\""+Cert+"\"");});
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
            CloseRelay(); tray.Dispose();
        };
        Shown+=(s,e)=>{
            try {
                string[] names=Distributions();
                distros.Items.AddRange(names);
                var choice=Path.Combine(Root,"distro.txt");
                if (File.Exists(choice)) distros.SelectedItem=File.ReadAllText(choice);
                if (names.Length==1) distros.SelectedIndex=0;
                if (distros.SelectedIndex>=0) Run("up");
                else output.Text="请选择已启用 Docker 集成的 WSL 2 发行版并点击启动。";
            } catch (Exception err) {output.Text="请先安装 WSL 2 并开启 Docker 集成。\r\n"+err.Message;}
        };
    }

    [STAThread]
    static int Main(string[] args) {
        ServicePointManager.SecurityProtocol=SecurityProtocolType.Tls12;
        if (args.Length==3 && args[0]=="--check") {
            smoke=true; distro=args[1];
            try {
                Prepare();
                var lines=Command("up",null,null);
                var result=ReadStatus();
                CheckWeb(result);
                lines+=Command("doctor",null,null);
                using (var client=new WebClient()) {
                    client.Proxy=null;
                    if (client.DownloadString(result.url+"/api/tasks").Trim()!="[]") throw new Exception("unexpected tasks");
                }
                Command("enable",null,Guid.NewGuid().ToString("N"));
                var secured=ReadStatus();
                if (String.IsNullOrEmpty(secured.tls_hash) || secured.remote.Length!=0)
                    throw new Exception("本机 HTTPS 范围错误");
                CheckWeb(secured);
                lines+="\nPASS Windows loopback, Web digest, vault and HTTPS certificate\n";
                File.WriteAllText(args[2],lines,Utf8);
                return result.running && result.vault && secured.running && secured.vault ? 0 : 2;
            } catch (Exception e) {File.WriteAllText(args[2],e.ToString(),Utf8);return 1;}
            finally { try {Command("stop",null,null);} catch(Exception) {} }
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
