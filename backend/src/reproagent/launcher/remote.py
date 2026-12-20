"""Local-only wizard. No public HTTP configuration endpoint, proxy trust or password arguments."""
from datetime import datetime, timedelta, timezone
from getpass import getpass
import ipaddress
import socket
import sys
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from .host import transact
from .state import database, new_state, read, release
from ..infrastructure.storage.access import Access


def private_ip(value):
    addr = ipaddress.IPv4Address(value)
    if not any(addr in ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("请选择主机上的局域网 IPv4 地址")
    return str(addr)


def issue(home, lan):
    now = datetime.now(timezone.utc)
    root = home / "private"
    root.mkdir(exist_ok=True)
    ca_key = root / "authority.key"
    ca_cert = root / "authority.crt"
    pem = serialization.Encoding.PEM
    def private(key):
        return key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    def builder(subject, issuer, key, days):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=days)))
    def name(label):
        return x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, label)])
    if ca_key.exists() or ca_cert.exists():
        signer = serialization.load_pem_private_key(ca_key.read_bytes(), password=None)
        ca = x509.load_pem_x509_certificate(ca_cert.read_bytes())
        if signer.public_key() != ca.public_key():
            raise ValueError("证书颁发机构密钥不匹配")
    else:
        signer = ec.generate_private_key(ec.SECP256R1())
        cn = name("ReproAgent local " + uuid4().hex[:10])
        ca = (builder(cn, cn, signer, 3650).add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
              .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
              .add_extension(x509.SubjectKeyIdentifier.from_public_key(signer.public_key()), False)
              .sign(signer, hashes.SHA256()))
        ca_key.write_bytes(private(signer))
        ca_cert.write_bytes(ca.public_bytes(pem))
    directory = home / "tls" / uuid4().hex
    directory.mkdir(parents=True)
    key = ec.generate_private_key(ec.SECP256R1())
    names = [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    if lan:
        names.append(x509.IPAddress(ipaddress.ip_address(lan)))
    leaf = (builder(name("ReproAgent"), ca.subject, key, 365).add_extension(
        x509.SubjectAlternativeName(names), False).add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), True)
        .add_extension(x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]), False)
        .sign(signer, hashes.SHA256()))
    (directory / "server.key").write_bytes(private(key))
    (directory / "server.pem").write_bytes(leaf.public_bytes(pem))
    (directory / "root.crt").write_bytes(ca.public_bytes(pem))
    print("请仅向自己的设备分发并信任公开根证书", directory / "root.crt")
    print("根证书 SHA-256", ca.fingerprint(hashes.SHA256()).hex())
    return directory.name


def configure(home, previous, options):
    if options.action == "disable" and not previous["tls"]:
        return previous
    lan = private_ip(options.lan) if options.action == "enable" and options.lan else ""
    bind = "" if options.windows_relay else lan
    if lan and bind:
        with socket.socket() as probe:
            probe.bind((lan, 0))
    print("HTTPS 地址范围", "127.0.0.1", lan, "端口", previous["port"])
    print("登录后可操作任务和管理设置。设备需要信任根证书。不会自动更改系统防火墙。")
    if not options.yes and input("确认切换并重启此实例？[y/N] ").lower() != "y":
        return previous
    password = None
    if not previous["tls"]:
        if options.password_stdin:
            password = sys.stdin.readline().rstrip("\r\n")
        else:
            password = getpass("设置实例密码（12 至 256 个字符）")
            if password != getpass("再次输入实例密码"):
                raise ValueError("两次密码不匹配")
        if not 12 <= len(password) <= 256 or not password.strip():
            raise ValueError("密码长度应为 12 至 256 个字符。")
    tls = issue(home, lan)

    def candidate():
        state = dict(previous)
        if password is not None:
            state = new_state(home, previous, previous["build"],
                              read(release(home, previous) / "release.json"), previous["key"])
            Access(database(home, state)).configure(password)
        state.update(tls=tls, lan=lan, bind=bind)
        return state
    return transact(home, previous, candidate)
