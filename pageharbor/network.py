"""A single, bounded GET path for documents, images and robots.txt."""

from __future__ import annotations

import ipaddress
import math
import re
import socket
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from threading import BoundedSemaphore, Event, Lock
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import certifi
import urllib3
from protego import Protego

from . import __version__

BOT = "PageHarbor"
AGENT = f"{BOT}/{__version__} (+https://github.com/X-u-e-B-a-o/PageHarbor)"
MIB = 1024 * 1024
MAX_PAGE = 5 * MIB
MAX_IMAGE = 20 * MIB
MAX_TRANSFER = 512 * MIB
MAX_REDIRECTS = 5
PER_HOST = 4
IMAGE_SPACING = 0.055
MEDIA = re.compile(
    r"\.(?:m3u8?|mp[234]|mov|m4[av]|mpe?g|webm|avi|mkv|flv|wm[av]|aac|ogg|ogv|wav|flac|ts|m4s|mpd|3gp)$",
    re.I,
)
REDIRECTS = {301, 302, 303, 307, 308}


AUTH_HOST = re.compile(
    r"(?:^|\.)(?:passport|oauth2?|signin|login|sso|qrlogin|identity|verify|idauth)(?:\.|$)", re.I
)
AUTH_PATH = re.compile(
    r"(?:^|/)(?:passport|oauth2?|sign-?in|login|account-login|member-login|sso|qrlogin|identity/verify|id-?verify|realname/verify)(?:[./_-]|$)",
    re.I,
)


VERIFY_PATH = re.compile(
    r"(?:^|/)(?:_+tmd_+|captcha|punish|security[-_]?check|human[-_]?verify|verify[-_]?captcha)(?:[./]|$)",
    re.I,
)


def is_verification_url(address: str) -> bool:
    """Identify dedicated challenge routes without reading their content."""
    parts = urlsplit(address)
    host = parts.hostname or ""
    path = unquote(parts.path)
    if AUTH_PATH.search(path) or host.startswith(("login.", "passport.", "identity.")):
        return False
    if VERIFY_PATH.search(path) or host.startswith(("captcha.", "verify.")):
        return True
    if host == "1688.com" or host.endswith(".1688.com"):
        return bool(re.search(r"(?:^|/)(?:verify|security|risk)(?:[./_-]|$)", path, re.I))
    return False


def is_auth_url(address: str) -> bool:
    parts = urlsplit(address)
    return bool(
        AUTH_HOST.search(parts.hostname or "")
        or AUTH_PATH.search(unquote(parts.path))
        or is_verification_url(address)
    )


class Skip(Exception):
    """A resource was unsuitable or unavailable."""


class RobotsDenied(Skip):
    """A matching robots.txt rule explicitly disallows automatic access."""


def retry_after(value: str) -> int | None:
    """Parse HTTP Retry-After, ignoring malformed or timezone-naive values."""
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return int(value) if len(value) < 10 else None
    try:
        until = parsedate_to_datetime(value)
        if until.tzinfo is not None:
            return max(0, math.ceil(until.timestamp() - time.time()))
    except (ValueError, OverflowError, TypeError, OSError):
        pass
    return None


class Halt(Exception):
    """Finish the job and keep already saved results."""


class Cancelled(Halt):
    pass


def normalize(value: str, base: str = "") -> str:
    """Keep query order and encoding intact. Fragments are not sent to a server."""
    value = value.strip()
    if not value or len(value) > 8192 or re.search(r"[\x00-\x1f\x7f\\]", value):
        raise Skip("请输入完整的公开网页地址。")
    if not base and "://" not in value:
        value = "https://" + value.lstrip("/")
    try:
        p = urlsplit(urljoin(base, value))
        if p.scheme not in ("https", "http") or not p.hostname or p.username is not None:
            raise Skip("仅支持不含账号密码的 HTTP 或 HTTPS 网址。")
        host = p.hostname.rstrip(".").encode("idna").decode().lower()
        if (
            not re.fullmatch(r"[a-z0-9.:-]+", host)
            or ("." not in host and ":" not in host)
            or host.endswith((".localhost", ".local", ".internal", ".home.arpa"))
        ):
            raise Skip("请使用公网域名，无法归档本地或内网地址。")
        try:
            _check_ip(host)
        except ValueError:
            if ":" in host:
                raise Skip("网址中的 IP 地址格式不正确。") from None
        if ":" in host:
            host = f"[{host}]"
        if p.port is not None and p.port != (443 if p.scheme == "https" else 80):
            raise Skip("只接受网页协议的默认端口（80 或 443）。")
        safe = "/-._~!$&'()*+,;=:@%"
        path = quote(p.path or "/", safe=safe)
        return urlunsplit((p.scheme, host, path, quote(p.query, safe=safe + "?"), ""))
    except (ValueError, UnicodeError) as e:
        raise Skip("网址格式不正确，请检查域名和端口。") from e


def _check_ip(address: str) -> None:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback:
        raise Skip("不访问本地、内网或保留地址。")


def resolve(host: str, port: int) -> list[str]:
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as e:
        raise Skip("无法解析域名，请检查网址或网络连接。") from e
    addresses = list(dict.fromkeys(rec[4][0] for rec in records))
    if not addresses:
        raise Skip("域名没有可用的公网地址。")
    for address in addresses:
        _check_ip(address)
    return sorted(addresses, key=lambda address: ":" in address)


def origin(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}"


def same_site(url: str, home: str) -> bool:
    return urlsplit(url).netloc.removeprefix("www.") == urlsplit(home).netloc.removeprefix("www.")


def check_transport(source: str, target: str):
    """Never send a path, query or new host over an HTTPS-to-HTTP redirect."""
    a, b = urlsplit(source), urlsplit(target)
    if a.scheme == "https" and b.scheme == "http":
        if a.query or b.query or a.path != "/" or b.path != "/" or a.hostname != b.hostname:
            raise Skip("跳转会把网址或参数发送到不加密的 HTTP 连接，已停止。")


def check_link(url: str, site: str = "") -> None:
    if site and not same_site(url, site):
        raise Skip("跳转到站外，已跳过。")
    if MEDIA.search(unquote(urlsplit(url).path)):
        raise Skip("不下载音频或视频。")


@dataclass
class Reply:
    url: str
    status: int
    headers: dict[str, str]
    data: bytes
    needs_login: bool = False

    @property
    def mime(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].lower().strip()


@contextmanager
def response_stream(pool, *args, **kwargs):
    """Return a pool slot even if we reject a redirect, error or large body early."""
    response = pool.urlopen(*args, pool_timeout=6, **kwargs)
    try:
        yield response
    finally:
        # A partially read stream is not reusable. Closing first drops that socket;
        # release_conn then makes the slot available. A drained body is already free.
        try:
            response.close()
        finally:
            response.release_conn()


class Client:
    def __init__(
        self,
        stop: Event,
        notify: Callable[[str], None] = lambda _: None,
        *,
        respect_robots: bool = False,
    ):
        self.stop = stop
        self.respect_robots = respect_robots
        self.limited: dict[str, str] = {}
        self.notify = notify
        self.rules: dict[str, Protego | str] = {}
        self.delays: dict[str, float] = {}
        self.last: dict[str, float] = {}
        self.received = 0
        self.requests = 0
        self._lock = Lock()
        self._gates = {}
        self._slots = {}
        self._policy_locks = {}
        self._pools = {}
        self._addresses = {}
        self._cooldown = {}

    def close(self):
        with self._lock:
            pools, self._pools = self._pools, {}
        for pool in pools.values():
            pool.close()

    def _pool(self, host, ip, port, tls):
        # Reuse only connections pinned to a public IP and this exact origin.
        key = (host, ip, port)
        with self._lock:
            if key not in self._pools:
                if tls:
                    pool = urllib3.HTTPSConnectionPool(
                        ip,
                        port,
                        maxsize=PER_HOST,
                        block=True,
                        server_hostname=host,
                        assert_hostname=host,
                        cert_reqs="CERT_REQUIRED",
                        ca_certs=certifi.where(),
                    )
                else:
                    pool = urllib3.HTTPConnectionPool(ip, port, maxsize=PER_HOST, block=True)
                self._pools[key] = pool
            return self._pools[key]

    def checkpoint(self) -> None:
        if self.stop.is_set():
            raise Cancelled("已停止，保留已保存的内容。")

    def _pace(self, url: str, kind: str) -> None:
        host, root = urlsplit(url).netloc, origin(url)
        with self._lock:
            gate = self._gates.setdefault(host, Lock())
        with gate:
            while True:
                self.checkpoint()
                with self._lock:
                    if root in self.limited:
                        raise Skip(self.limited[root])
                    interval = max(
                        IMAGE_SPACING if kind == "image" else 1.0, self.delays.get(root, 0)
                    )
                    next_start = max(
                        self.last.get(host, -1000.0) + interval, self._cooldown.get(host, 0)
                    )
                    remaining = next_start - time.monotonic()
                    if remaining <= 0:
                        if self.requests >= 1200 or self.received >= MAX_TRANSFER:
                            raise Halt("已达到单次任务的下载上限。")
                        self.last[host] = time.monotonic()
                        self.requests += 1
                        return
                self.stop.wait(remaining)

    def _get(self, url: str, kind: str) -> Reply:
        host = urlsplit(url).netloc
        with self._lock:
            slots = self._slots.setdefault(host, BoundedSemaphore(PER_HOST))
        with slots:
            self.checkpoint()
            return self._read(url, kind)

    def _read(self, url: str, kind: str) -> Reply:
        p = urlsplit(url)
        tls = p.scheme == "https"
        port = 443 if tls else 80
        host = p.hostname or ""
        with self._lock:
            ips = self._addresses.get((host, port))
        if ips is None:
            addresses = resolve(host, port)
            with self._lock:
                ips = self._addresses.setdefault((host, port), addresses)
        self._pace(url, kind)
        headers = {
            "Host": p.netloc,
            "User-Agent": AGENT,
            "Accept-Encoding": "gzip, deflate",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
            "Accept": {
                "page": "text/html,application/xhtml+xml;q=0.95,text/plain;q=0.9,image/*;q=0.7",
                "image": "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8",
                "robots": "text/plain,*/*;q=0.1",
            }[kind],
        }
        target = p.path + ("?" + p.query if p.query else "")
        # Connect to the checked address itself, retaining SNI and certificate checks.
        for ip in ips[:2]:
            pool = self._pool(host, ip, port, tls)
            try:
                with response_stream(
                    pool,
                    "GET",
                    target,
                    headers=headers,
                    preload_content=False,
                    redirect=False,
                    retries=False,
                    timeout=urllib3.Timeout(connect=6, read=12),
                ) as r:
                    reply = Reply(url, r.status, {k.lower(): v for k, v in r.headers.items()}, b"")
                    if (
                        r.status in REDIRECTS
                        or r.status == 429
                        or (r.status >= 400 and (kind != "page" or r.status not in (403, 503)))
                    ):
                        return reply
                    if reply.mime.startswith(("audio/", "video/")):
                        raise Skip("不下载音频或视频。")
                    limit = {"page": MAX_PAGE, "image": MAX_IMAGE, "robots": MIB}[kind]
                    if kind == "page" and reply.mime.startswith("image/"):
                        limit = MAX_IMAGE
                    if (
                        kind == "page"
                        and reply.mime
                        not in ("text/html", "application/xhtml+xml", "text/plain", "")
                        and not reply.mime.startswith("image/")
                    ):
                        raise Skip("此地址没有返回可归档的网页或图片。")
                    if (
                        kind == "image"
                        and reply.mime
                        and not (
                            reply.mime.startswith("image/")
                            or reply.mime == "application/octet-stream"
                        )
                    ):
                        raise Skip("图片地址未返回图片。")
                    length = reply.headers.get("content-length", "")
                    if length.isdigit() and (len(length) > 12 or int(length) > limit):
                        raise Skip(f"文件超过 {limit // MIB} MB，已跳过。")
                    body = bytearray()
                    started = time.monotonic()
                    for block in r.stream(64 * 1024, decode_content=True):
                        self.checkpoint()
                        with self._lock:
                            self.received += len(block)
                            if self.received > MAX_TRANSFER:
                                raise Halt("单次任务已达到 512 MB 上限。")
                        if len(body) + len(block) > limit:
                            raise Skip("资源过大，已跳过。")
                        if time.monotonic() - started > 45:
                            raise Skip("下载超时，已跳过。")
                        body.extend(block)
                    reply.data = bytes(body)
                    return reply
            except urllib3.exceptions.SSLError as e:
                raise Skip("证书校验失败，请检查网址及网站证书。") from e
            except (
                urllib3.exceptions.ConnectTimeoutError,
                urllib3.exceptions.NewConnectionError,
            ) as e:
                if ip != ips[:2][-1]:
                    continue
                raise Skip("连接网站失败，请检查网络或稍后再试。") from e
            except (OSError, urllib3.exceptions.HTTPError) as e:
                raise Skip("读取网站失败或超时，请稍后再试。") from e
        raise Skip("没有可用的公网连接。")

    def _request(self, url: str, kind: str) -> Reply:
        reply = self._get(url, kind)
        if reply.status != 429:
            return reply
        delay = retry_after(reply.headers.get("retry-after", ""))
        # One retry only if the server explicitly invites a short wait.
        if delay is not None and delay <= 30:
            wait = max(1, delay)
            host = urlsplit(url).netloc
            with self._lock:
                self._cooldown[host] = max(time.monotonic() + wait, self._cooldown.get(host, 0))
            self.notify(f"{host} 请求限流，等待 {wait} 秒后重试一次")
            if self.stop.wait(wait):
                self.checkpoint()
            reply = self._get(url, kind)
        return reply

    @staticmethod
    def _rate_limit_message(reply: Reply) -> str:
        delay = retry_after(reply.headers.get("retry-after", ""))
        when = f"至少等待 {delay} 秒后" if delay else "稍后"
        return f"网站限制了访问频率（HTTP 429），请{when}再试。"

    def _robots(self, root: str) -> Protego:
        self.notify("正在检查 " + urlsplit(root).netloc + " 的抓取规则")
        url = root + "/robots.txt"
        for _ in range(MAX_REDIRECTS + 1):
            reply = self._request(url, "robots")
            if reply.status in REDIRECTS:
                url = normalize(reply.headers.get("location", ""), url)
                check_link(url)
                continue
            if reply.status in (404, 410):
                return Protego.parse("")
            if reply.status == 429:
                raise Skip(self._rate_limit_message(reply))
            if not 200 <= reply.status < 300 or b"<html" in reply.data[:1024].lower():
                raise Skip(f"无法确认 robots.txt 规则（HTTP {reply.status}），已停止访问该站。")
            rules = Protego.parse(reply.data.decode("utf-8-sig", "replace"))
            rate = rules.request_rate(BOT)
            delay = max(
                0.0,
                rules.crawl_delay(BOT) or 0,
                rate.seconds / max(1, rate.requests) if rate else 0,
            )
            if delay > 60:
                raise Skip("网站要求的访问间隔超过 60 秒，本次不再请求该站。")
            self.delays[root] = delay
            return rules
        raise Skip("robots.txt 跳转次数过多。")

    def allowed(self, url: str) -> None:
        root = origin(url)
        with self._lock:
            policy_lock = self._policy_locks.setdefault(root, Lock())
        with policy_lock:
            if root not in self.rules:
                try:
                    self.rules[root] = self._robots(root)
                except Skip as e:
                    self.rules[root] = str(e)
            rule = self.rules[root]
        if isinstance(rule, str):
            raise Skip(rule)
        if not rule.can_fetch(url, BOT):
            raise RobotsDenied(
                f"{urlsplit(url).netloc} 的 robots.txt 要求通用爬虫不访问此地址。PageHarbor 已按所选规则停止。"
            )

    def fetch(self, url: str, kind: str = "page", site: str = "") -> Reply:
        url = normalize(url)
        for _ in range(MAX_REDIRECTS + 1):
            self.checkpoint()
            check_link(url, site)
            if origin(url) in self.limited:
                raise Skip(self.limited[origin(url)])
            if self.respect_robots:
                self.allowed(url)
            reply = self._request(url, kind)
            if reply.status in REDIRECTS:
                target = normalize(reply.headers.get("location", ""), url)
                check_transport(url, target)
                if kind == "page" and is_auth_url(target):
                    # Only the interactive browser follows the sign-in flow.
                    # Keep the original public URL as the job's sole target.
                    return Reply(url, reply.status, {}, b"", needs_login=True)
                url = target
                continue
            if reply.status == 429:
                with self._lock:
                    self.limited[origin(url)] = self._rate_limit_message(reply)
                if kind == "page" or same_site(url, site):
                    raise Halt(self.limited[origin(url)])
                raise Skip(self.limited[origin(url)])
            if not 200 <= reply.status < 300 and not (
                kind == "page" and reply.status in (403, 503)
            ):
                raise Skip(f"网站返回 HTTP {reply.status}，已跳过。")
            directives = set(re.findall("[a-z]+", reply.headers.get("x-robots-tag", "").lower()))
            if "noarchive" in directives or "none" in directives:
                raise Skip("该资源声明不允许归档，已跳过。")
            if (
                kind == "image" or reply.mime.startswith("image/")
            ) and "noimageindex" in directives:
                raise Skip("网站要求不收录图片。")
            return reply
        raise Skip("网页跳转次数过多。")
