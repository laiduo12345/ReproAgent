// This console helper inherits the Windows user's proxy configuration.
// It receives only the model origin for resolution. The relay only dials loopback.
using System;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Text;
using System.Threading;

static class ModelProxy {
    static int Main(string[] args) {
        try {
            if (args.Length == 1 && args[0] == "--check")
                return WebRequest.GetSystemWebProxy() == null ? 1 : 0;
            if (args.Length == 2 && args[0] == "--port") {
                var listener = new TcpListener(IPAddress.Loopback, Int32.Parse(args[1]));
                listener.ExclusiveAddressUse = true;
                try { listener.Start(); }
                catch (SocketException) { return 3; }
                finally { listener.Stop(); }
                return 0;
            }
            if (args.Length == 1 && args[0] == "--resolve") {
                var origin = new Uri(Console.ReadLine(), UriKind.Absolute);
                if ((origin.Scheme != "https" && origin.Scheme != "http") || origin.UserInfo.Length != 0 ||
                    origin.PathAndQuery != "/" || origin.Fragment.Length != 0) return 2;
                var proxy = WebRequest.GetSystemWebProxy().GetProxy(origin);
                if (proxy == null || proxy == origin) Console.WriteLine("DIRECT");
                else {
                    if (proxy.UserInfo.Length != 0 || (proxy.Scheme != "http" && proxy.Scheme != "https")) return 2;
                    Console.WriteLine(proxy.GetLeftPart(UriPartial.Authority));
                }
                return 0;
            }
            bool http = args.Length == 2 && args[0] == "--http";
            if (!http && (args.Length != 3 || args[0] != "--relay")) return 2;
            var proxyUri = new Uri(args[1], UriKind.Absolute);
            if (proxyUri.UserInfo.Length != 0 ||
                (proxyUri.Scheme != "http" && proxyUri.Scheme != "https")) return 2;
            IPAddress ip = IPAddress.Loopback;
            if (proxyUri.Host != "localhost" &&
                (!IPAddress.TryParse(proxyUri.DnsSafeHost, out ip) || !IPAddress.IsLoopback(ip))) return 2;
            if (!http) {
                var target = new Uri("https://" + args[2]);
                if (target.Host + ":" + target.Port != args[2]) return 2;
            }
            using (var socket = new TcpClient(ip.AddressFamily)) {
                socket.Connect(ip, proxyUri.Port);
                System.IO.Stream stream = socket.GetStream();
                if (proxyUri.Scheme == "https") {
                    var tls = new SslStream(stream);
                    tls.AuthenticateAsClient(proxyUri.DnsSafeHost);
                    stream = tls;
                }
                var input = Console.OpenStandardInput();
                var output = Console.OpenStandardOutput();
                if (http) {
                    input.CopyTo(stream, 16384);
                    stream.CopyTo(output, 16384);
                    return 0;
                }
                var request = Encoding.ASCII.GetBytes("CONNECT " + args[2] + " HTTP/1.1\r\nHost: " + args[2] + "\r\n\r\n");
                stream.Write(request, 0, request.Length);
                var send = new Thread(() => {
                    try { input.CopyTo(stream, 16384); }
                    catch (Exception) {}
                    finally { socket.Close(); }
                });
                send.IsBackground = true;
                send.Start();
                stream.CopyTo(output, 16384);
            }
            return 0;
        } catch (Exception) {
            // Never include proxy settings, PAC URLs or request data in logs.
            return 1;
        }
    }
}
