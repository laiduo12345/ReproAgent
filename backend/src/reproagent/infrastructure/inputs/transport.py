"""Only this broker talks to the Internet. One CLI invocation has one origin."""
import json
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urljoin, urlsplit, unquote

import httpx

from reproagent.infrastructure.search.public import is_public_documentation_url, _resolve, public_client


@dataclass(frozen=True)
class Request:
    url: str
    target: str
    git: bool = False
    ref: str = ""
    extract: bool = False
    digest: str = ""


def destination(url):
    if not is_public_documentation_url(url):
        raise ValueError("需要公开且不含凭据的 HTTPS 链接")
    parsed = urlsplit(url)
    if parsed.port not in (None, 443) or parsed.fragment or re.search(
        r"(?i)(?:[?&])(?:token|auth|signature|key|password|api[_-]?key|access_token|sig|x-amz-signature)=",
        unquote(url)
    ):
        raise ValueError("不接受签名链接、凭据、非 HTTPS 端口或锚点")
    return url


def parse_command(argv: list[str], extract: bool, sha256: str) -> Request:
    from .tree import safe_path

    if len(argv) > 16 or sum(map(len, argv)) > 5000:
        raise ValueError("命令过长")
    match argv:
        case ["curl", "--fail", "--output", target, url] | ["curl", "-o", target, url]:
            if sha256 and not re.fullmatch("[0-9a-f]{64}", sha256):
                raise ValueError("无效 SHA-256")
            return Request(destination(url), safe_path(target), extract=extract, digest=sha256)
        case ["git", "clone", *options, url, target]:
            if options[:2] == ["--depth", "1"]:
                options = options[2:]
            if options and (len(options) != 2 or options[0] not in ("--branch", "--commit") or
                            not re.fullmatch("[a-zA-Z0-9_][a-zA-Z0-9_./-]{0,199}", options[1])
                            or ".." in options[1] or "//" in options[1]):
                raise ValueError("只支持 --depth 1、--branch 或 --commit")
            if options and options[0] == "--commit" and not re.fullmatch("[0-9a-f]{40}", options[1]):
                raise ValueError("需要完整提交 ID")
            if extract or sha256 or urlsplit(url).query:
                raise ValueError("Git 请求不接受查询参数或文件选项")
            return Request(destination(url.rstrip("/")), safe_path(target), True, options[1] if options else "")
    raise ValueError("请使用 git clone [--branch REF] URL DIR 或 curl --fail --output FILE URL")


def redirect(source: str, location: str) -> str:
    # GitHub issues serve public files via one temporary, signed object URL.
    # Accept only the service-issued redirect for this file ID, never a supplied signed URL.
    url = urljoin(source, location)
    origin, target = urlsplit(source), urlsplit(url)
    match = re.fullmatch(r"/user-attachments/files/(\d+)/[^/]+", origin.path)
    if (origin.hostname == "github.com" and match and not origin.query
            and target.netloc == "objects.githubusercontent.com" and not target.fragment
            and re.fullmatch(r"/github-production-repository-file-[a-f0-9]+/\d+/" + match[1], target.path)
            and len(url) <= 8192 and not re.search(r"[\s\x00-\x1f\x7f\\]", url)):
        destination(target._replace(query="").geturl())
        keys = parse_qs(target.query, keep_blank_values=True)
        if ("X-Amz-Signature" in keys and keys.keys() <= {
            "X-Amz-Signature", "X-Amz-Algorithm", "X-Amz-Credential", "X-Amz-Date", "X-Amz-Expires",
            "X-Amz-SignedHeaders", "X-Amz-Security-Token", "response-content-disposition", "response-content-type",
        }):
            return url
    return destination(url)


async def upstream(url, *, body, headers, charge):
    # Pinned TLS with a fresh client on each hop. Never forward credentials or arbitrary headers.
    destination(url)
    for attempt in range(6):
        target = httpx.URL(url)
        host = target.raw_host.decode()
        await charge()
        ip = await _resolve(host, 443)
        async with public_client(host, 60) as client:
            async with client.stream(
                "GET" if body is None else "POST", target.copy_with(host=ip), content=body,
                headers={"Host": target.netloc.decode(), "Accept-Encoding": "identity",
                         "User-Agent": "git/2.39 (ReproAgent)", **headers}, extensions={"sni_hostname": host}
            ) as response:
                if response.status_code in {301, 302, 303, 307, 308} and body is None and response.headers.get("location"):
                    url = redirect(url, response.headers["location"])
                    continue
                if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                    raise ValueError(f"公开来源响应异常 (HTTP {response.status_code})")
                if response.headers.get("content-type", "").lower().startswith("text/html"):
                    raise ValueError("需要文件直链，收到了网页")
                async for chunk in response.aiter_raw(65536):
                    yield chunk
                return
    raise ValueError("重定向次数过多")


async def relay(reader, writer, request, charge, progress):
    while line := await reader.readline():
        route, size, protocol = json.loads(line)
        if type(size) is not int or not 0 <= size <= 1024 * 1024 or protocol not in ("", "version=2"):
            raise ValueError("无效下载请求")
        url, headers, body = request.url, {}, None
        if not request.git:
            if route != "/file" or size:
                raise ValueError("仅允许读取指定文件")
        else:
            if route == "/repo/git-upload-pack" and size:
                body = await reader.readexactly(size)
                headers["Content-Type"] = "application/x-git-upload-pack-request"
            elif route != "/repo/info/refs?service=git-upload-pack" or size:
                raise ValueError("仅允许只读 Git 操作")
            url += route.removeprefix("/repo")
            if protocol:
                headers["Git-Protocol"] = protocol
        async for block in upstream(url, body=body, headers=headers, charge=charge):
            await progress(len(block))
            writer.write(len(block).to_bytes(4, "big") + block)
            await writer.drain()
        writer.write(bytes(4))
        await writer.drain()
        if not request.git:
            return
