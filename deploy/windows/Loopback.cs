using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Threading.Tasks;

// Used only when the ordinary WSL localhost connection is refused.
// Never claim a port already served by WSL or another Windows application.
sealed class Loopback : IDisposable {
    readonly TcpListener listener;
    readonly Func<ProcessStartInfo> command;
    readonly HashSet<TcpClient> clients = new HashSet<TcpClient>();
    bool closed;
    internal readonly int Port;

    internal Loopback(int port, Func<ProcessStartInfo> start) {
        command = start;
        listener = new TcpListener(IPAddress.Loopback, port);
        listener.ExclusiveAddressUse = true;
        listener.Start();
        Port = ((IPEndPoint)listener.LocalEndpoint).Port;
        Serve();
    }

    async void Serve() {
        try {
            while (true) {
                var client = await listener.AcceptTcpClientAsync().ConfigureAwait(false);
                lock (clients) {
                    if (closed || clients.Count >= 32) { client.Close(); continue; }
                    clients.Add(client);
                }
                Forward(client);
            }
        } catch (ObjectDisposedException) {}
        catch (SocketException) { Dispose(); }
    }

    static async Task Send(Stream source, Stream destination) {
        var buffer = new byte[32768];
        int size;
        while ((size = await source.ReadAsync(buffer, 0, buffer.Length).ConfigureAwait(false)) > 0) {
            await destination.WriteAsync(buffer, 0, size).ConfigureAwait(false);
            await destination.FlushAsync().ConfigureAwait(false);
        }
    }

    async void Forward(TcpClient client) {
        try {
            using (client)
            using (var process = Process.Start(command())) {
                var stream = client.GetStream();
                var errors = process.StandardError.BaseStream.CopyToAsync(Stream.Null);
                var send = Send(stream, process.StandardInput.BaseStream);
                var receive = process.StandardOutput.BaseStream.CopyToAsync(stream);
                await Task.WhenAny(send, receive).ConfigureAwait(false);
                process.StandardInput.Close();
                client.Close();
                await Task.WhenAll(send, receive, errors).ConfigureAwait(false);
            }
        } catch (Exception e) { Trace.WriteLine(e.GetType().Name); }
        finally { lock (clients) clients.Remove(client); }
    }

    public void Dispose() {
        lock (clients) {
            if (closed) return;
            closed = true;
            listener.Stop();
            foreach (var client in clients) client.Close();
        }
    }
}
