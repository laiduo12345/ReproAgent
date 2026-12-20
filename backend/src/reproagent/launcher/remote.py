"""Local-only wizard. No public HTTP configuration endpoint, proxy trust or password arguments."""
from getpass import getpass
import ipaddress
import socket
import sys

from .host import transact
from .state import database, new_state, read, release
from ..infrastructure.storage.access import Access


def private_ip(value):
    addr = ipaddress.IPv4Address(value)
    if not any(addr in ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("请选择主机上的局域网 IPv4 地址")
    return str(addr)


def configure(home, previous, options):
    protected = bool(previous.get("auth") or previous["tls"])
    if options.action == "disable" and not protected:
        return previous
    lan = private_ip(options.lan) if options.action == "enable" and options.lan else ""
    bind = "" if options.windows_relay else lan
    if lan and bind:
        with socket.socket() as probe:
            probe.bind((lan, 0))
    print("HTTP 地址范围", "127.0.0.1", lan, "端口", previous["port"])
    print("登录后可操作任务和管理设置。HTTP 连接仅适用于可信局域网。不会自动更改系统防火墙。")
    if not options.yes and input("确认切换并重启此实例？[y/N] ").lower() != "y":
        return previous
    password = None
    if not protected:
        if options.password_stdin:
            password = sys.stdin.readline().rstrip("\r\n")
        else:
            password = getpass("设置实例密码（12 至 256 个字符）")
            if password != getpass("再次输入实例密码"):
                raise ValueError("两次密码不匹配")
        if not 12 <= len(password) <= 256 or not password.strip():
            raise ValueError("密码长度应为 12 至 256 个字符。")

    def candidate():
        state = dict(previous)
        if password is not None:
            state = new_state(home, previous, previous["build"],
                              read(release(home, previous) / "release.json"), previous["key"])
            Access(database(home, state)).configure(password)
        state.update(tls="", auth=True, lan=lan, bind=bind)
        return state
    return transact(home, previous, candidate)
