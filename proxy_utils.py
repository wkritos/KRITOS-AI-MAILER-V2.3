from typing import Any, NamedTuple, Optional
from urllib.parse import quote, unquote, urlsplit


class ProxyInfo(NamedTuple):
    scheme: str
    host: str
    port: int
    username: Optional[str]
    password: Optional[str]


def parse_proxy_info(value: str) -> ProxyInfo:
    raw = value.strip()
    if not raw:
        raise ValueError("Proxy address is empty.")

    if "://" not in raw:
        legacy_parts = raw.split(":")
        if len(legacy_parts) == 4 and legacy_parts[1].isdigit():
            host, port, username, password = legacy_parts
            raw = (
                f"http://{quote(username, safe='')}:{quote(password, safe='')}"
                f"@{host}:{port}"
            )
        else:
            raw = f"http://{raw}"

    try:
        parsed = urlsplit(raw)
        scheme = parsed.scheme.lower()
        if scheme not in {"http", "socks4", "socks5"}:
            raise ValueError(f"Unsupported proxy scheme: {scheme or 'missing'}")
        if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ValueError("Proxy address must not include a path, query, or fragment.")
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid proxy address: {exc}") from exc

    if not host or port is None or not 1 <= port <= 65535:
        raise ValueError("Proxy address must include a valid host and port.")

    username = unquote(parsed.username) if parsed.username is not None else None
    password = unquote(parsed.password) if parsed.password is not None else None
    if parsed.password is not None and parsed.username is None:
        raise ValueError("Proxy password requires a username.")

    return ProxyInfo(scheme, host, port, username, password)


def normalize_proxy(value: str) -> str:
    proxy = parse_proxy_info(value)
    host = f"[{proxy.host}]" if ":" in proxy.host else proxy.host
    credentials = ""
    if proxy.username is not None:
        credentials = quote(proxy.username, safe="")
        if proxy.password is not None:
            credentials += f":{quote(proxy.password, safe='')}"
        credentials += "@"
    return f"{proxy.scheme}://{credentials}{host}:{proxy.port}"


def mask_proxy(value: str) -> str:
    proxy = parse_proxy_info(value)
    host = f"[{proxy.host}]" if ":" in proxy.host else proxy.host
    return f"{proxy.scheme}://{host}:{proxy.port}"


def create_proxy_socket(
    value: str,
    destination_host: str,
    destination_port: int,
    timeout: Optional[float],
    socks_module: Any,
    socket_module: Any,
) -> Any:
    proxy = parse_proxy_info(value)
    proxy_types = {
        "http": socks_module.HTTP,
        "socks4": socks_module.SOCKS4,
        "socks5": socks_module.SOCKS5,
    }
    family = socket_module.AF_INET6 if ":" in proxy.host else socket_module.AF_INET
    sock = socks_module.socksocket(family, socket_module.SOCK_STREAM)
    try:
        if timeout is not None:
            if not timeout:
                raise ValueError("Non-blocking proxy sockets are not supported.")
            sock.settimeout(timeout)
        sock.set_proxy(
            proxy_types[proxy.scheme],
            proxy.host,
            proxy.port,
            True,
            proxy.username,
            proxy.password,
        )
        sock.connect((destination_host, destination_port))
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise
    return sock
