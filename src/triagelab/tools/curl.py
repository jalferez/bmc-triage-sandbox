"""curl, for talking to the BMC's Redfish service and the firmware repo.

On the BMC: https://localhost, https://127.0.0.1 or its own IP. From the host:
only the BMC's IP (the host has no web server of its own), and only while the
BMC's network settings are right. The BMC has a self-signed cert like every
BMC out of the box, so you need -k. Plain http:// is refused (port 80 is
closed).

http://fwrepo.lab is the firmware repo: images and release notes, plain http
like most internal mirrors.

Supports the flags people actually use for Redfish:
  -k -s -S -i -v -f -L -u USER[:PASS] -X METHOD -H 'Name: value'
  -d DATA / --data / --data-raw / --json DATA (@file reads a file), -o FILE
"""

from __future__ import annotations

import base64
import getpass
import sys
from http import HTTPStatus
from pathlib import Path
from urllib.parse import urlsplit

from triagelab.core import eventsvc, firmware, netcheck
from triagelab.redfish import client
from triagelab.tools.common import Env, Usage

VERSION = "curl 8.5.0 (x86_64-pc-linux-gnu) libcurl/8.5.0 OpenSSL/3.0.13"
USER_AGENT = "curl/8.5.0"

HELP = """\
Usage: curl [options...] <url>
 -d, --data <data>          HTTP POST data (@file to read it from a file)
     --data-raw <data>      HTTP POST data, '@' allowed
     --json <data>          HTTP POST JSON (sets the JSON headers)
 -f, --fail                 Fail silently (no output at all) on HTTP errors
 -H, --header <header>      Pass custom header(s) to server
 -i, --include              Include protocol response headers in the output
 -k, --insecure             Allow insecure server connections (self-signed cert)
 -L, --location             Follow redirects
 -o, --output <file>        Write to file instead of stdout
 -s, --silent               Silent mode
 -S, --show-error           Show error even when -s is used
 -u, --user <user:password> Server user and password
 -v, --verbose              Make the operation more talkative
 -X, --request <method>     Specify request method to use
 -V, --version              Show version number and quit"""

# flags that take a value
_LONG_ARG = {
    "--user": "u",
    "--request": "X",
    "--header": "H",
    "--data": "d",
    "--data-raw": "data-raw",
    "--data-binary": "d",
    "--json": "json",
    "--output": "o",
    "--connect-timeout": "skip",
    "--max-time": "skip",
    "-m": "skip",
}
_LONG_FLAG = {
    "--insecure": "k",
    "--silent": "s",
    "--show-error": "S",
    "--include": "i",
    "--verbose": "v",
    "--fail": "f",
    "--location": "L",
    "--compressed": "",
    "--globoff": "",
    "--help": "h",
    "--version": "V",
}
_SHORT_ARG = set("uXHdo")
_SHORT_FLAG = set("ksSivfLgVh")


class _Opts:
    def __init__(self) -> None:
        self.flags: set[str] = set()
        self.user: str | None = None
        self.method: str | None = None
        self.headers: list[tuple[str, str]] = []
        self.data: list[str] = []
        self.json = False
        self.output: str | None = None
        self.url: str | None = None


def _take(opts: _Opts, key: str, value: str) -> None:
    if key == "u":
        opts.user = value
    elif key == "X":
        opts.method = value
    elif key == "H":
        name, sep, val = value.partition(":")
        if not sep:
            return  # curl ignores a header without a colon
        opts.headers.append((name.strip(), val.strip()))
    elif key == "d":
        opts.data.append(_read_at(value))
    elif key == "data-raw":
        opts.data.append(value)
    elif key == "json":
        opts.data.append(_read_at(value))
        opts.json = True
    elif key == "o":
        opts.output = value


def _read_at(value: str) -> str:
    if not value.startswith("@"):
        return value
    name = value[1:]
    try:
        return sys.stdin.read() if name == "-" else Path(name).read_text()
    except OSError:
        print(f'Warning: Couldn\'t read data from file "{name}", this makes an empty POST.')
        return ""


def parse(args: list[str]) -> _Opts:
    opts = _Opts()
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("--"):
            name, eq, val = a.partition("=")
            if name in _LONG_ARG:
                if not eq:
                    i += 1
                    if i >= len(args):
                        raise Usage(f"curl: option {name}: requires parameter")
                    val = args[i]
                _take(opts, _LONG_ARG[name], val)
            elif name in _LONG_FLAG:
                opts.flags.add(_LONG_FLAG[name])
            else:
                raise Usage(
                    f"curl: option {a}: is unknown\ncurl: try 'curl --help' for more information"
                )
        elif a.startswith("-") and len(a) > 1:
            # bundled short flags: -sk, -sku admin:admin, -XPOST
            j = 1
            while j < len(a):
                c = a[j]
                if c in _SHORT_ARG:
                    val = a[j + 1 :]
                    if not val:
                        i += 1
                        if i >= len(args):
                            raise Usage(f"curl: option -{c}: requires parameter")
                        val = args[i]
                    _take(opts, c, val)
                    break
                if c == "m":
                    i += 1
                    break
                if c not in _SHORT_FLAG:
                    raise Usage(
                        f"curl: option -{c}: is unknown\n"
                        "curl: try 'curl --help' for more information"
                    )
                opts.flags.add(c)
                j += 1
        else:
            opts.url = a
        i += 1
    return opts


def _fail(opts: _Opts, code: int, msg: str) -> int:
    if "s" not in opts.flags or "S" in opts.flags:
        print(f"curl: ({code}) {msg}", file=sys.stderr)
    return code


def curl(env: Env, args: list[str]) -> int:
    opts = parse(args)
    if "h" in opts.flags:
        print(HELP)
        return 0
    if "V" in opts.flags:
        print(VERSION)
        return 0
    if not opts.url:
        print("curl: no URL specified\ncurl: try 'curl --help' for more information")
        return 2

    raw = opts.url if "://" in opts.url else f"http://{opts.url}"
    url = urlsplit(raw)
    host = url.hostname or ""
    with env.session() as s:
        bmc_ip = s.node.manager.ip_address
        reachable = netcheck.bmc_reachable(s.node)
    if url.scheme not in ("http", "https"):
        return _fail(opts, 1, f'Protocol "{url.scheme}" not supported')
    if host == firmware.REPO_HOST:
        return _repo(opts, url, firmware.repo_get)
    if host in eventsvc.LISTENER_HOSTS:
        return _repo(opts, url, lambda path: _listener(env, path), name="sbx-monitor")
    if env.ctx == "host" and host == bmc_ip and not reachable:
        port = url.port or (443 if url.scheme == "https" else 80)
        msg = f"Failed to connect to {host} port {port} after 3002 ms: Timeout was reached"
        return _fail(opts, 28, msg)
    # on the BMC its own web server is local; from the host it's across the network
    local = env.ctx == "bmc" and host in ("localhost", "127.0.0.1")
    if host in ("localhost", "127.0.0.1") and not local:
        port = url.port or (443 if url.scheme == "https" else 80)
        msg = f"Failed to connect to {host} port {port} after 0 ms: Couldn't connect to server"
        return _fail(opts, 7, msg)
    if not local and host != bmc_ip:
        if host.replace(".", "").isdigit():
            port = url.port or (443 if url.scheme == "https" else 80)
            msg = f"Failed to connect to {host} port {port} after 3002 ms: Timeout was reached"
            return _fail(opts, 7, msg)
        return _fail(opts, 6, f"Could not resolve host: {host}")
    port = url.port or (443 if url.scheme == "https" else 80)
    addr = "127.0.0.1" if host == "localhost" else host
    if url.scheme == "http" or port != 443:
        msg = f"Failed to connect to {host} port {port} after 0 ms: Couldn't connect to server"
        return _fail(opts, 7, msg)

    verbose = "v" in opts.flags
    if verbose:
        _err(f"*   Trying {addr}:443...")
        _err(f"* Connected to {host} ({addr}) port 443")
        _err("* TLSv1.3 (OUT), TLS handshake, Client hello (1):")
        _err("* TLSv1.3 (IN), TLS handshake, Server hello (2):")
    if "k" not in opts.flags:
        if verbose:
            _err("* SSL certificate problem: self-signed certificate")
            _err(f"* Closing connection to {host}")
        return _fail(
            opts,
            60,
            "SSL certificate problem: self-signed certificate\n"
            "More details here: https://curl.se/docs/sslcerts.html\n\n"
            "curl failed to verify the legitimacy of the server and therefore could not\n"
            "establish a secure connection to it. To learn more about this situation and\n"
            "how to fix it, please visit the web page mentioned above.",
        )
    if verbose:
        _err("* SSL connection using TLSv1.3 / TLS_AES_256_GCM_SHA384")
        _err("* Server certificate:")
        _err("*  subject: C=US; O=Sandbox Devices; CN=sbx-bmc")
        _err("*  issuer: C=US; O=Sandbox Devices; CN=sbx-bmc")
        _err("*  SSL certificate verify result: self-signed certificate (18), continuing anyway.")

    body = "&".join(opts.data).encode()
    method = (opts.method or ("POST" if opts.data else "GET")).upper()
    headers: list[tuple[str, str]] = [
        ("Host", host),
        ("User-Agent", USER_AGENT),
        ("Accept", "application/json" if opts.json else "*/*"),
    ]
    if opts.user is not None:
        name, sep, pw = opts.user.partition(":")
        if not sep:
            pw = getpass.getpass(f"Enter host password for user '{name}':")
        token = base64.b64encode(f"{name}:{pw}".encode()).decode()
        headers.append(("Authorization", f"Basic {token}"))
    if opts.data:
        ctype = "application/json" if opts.json else "application/x-www-form-urlencoded"
        headers.append(("Content-Type", ctype))
    # -H replaces a default header with the same name
    given = {k.lower() for k, _ in opts.headers}
    headers = [(k, v) for k, v in headers if k.lower() not in given] + opts.headers

    target = url.path or "/"
    if url.query:
        target += f"?{url.query}"
    if verbose:
        _err(f"> {method} {target} HTTP/1.1")
        for k, v in headers:
            _err(f"> {k}: {v}")
        _err(">")

    res = client.request(env.store, method, target, headers, body)
    phrase = HTTPStatus(res.status).phrase if res.status in HTTPStatus._value2member_map_ else ""
    status_line = f"HTTP/1.1 {res.status} {phrase}".rstrip()
    resp_headers = [("Server", "sbx-redfishd"), *((_title(k), v) for k, v in res.headers)]
    if verbose:
        _err(f"< {status_line}")
        for k, v in resp_headers:
            _err(f"< {k}: {v}")
        _err("<")

    if "f" in opts.flags and res.status >= 400:
        if verbose:
            _err(f"* Connection #0 to host {host} left intact")
        return _fail(opts, 22, f"The requested URL returned error: {res.status}")

    out = res.body.decode(errors="replace")
    if "i" in opts.flags:
        out = "\r\n".join([status_line, *(f"{k}: {v}" for k, v in resp_headers), "", out])
    _write(opts, out)
    if verbose:
        _err(f"* Connection #0 to host {host} left intact")
    return 0


def _write(opts: _Opts, out: str) -> None:
    if not opts.output or opts.output == "-":
        sys.stdout.write(out)
        sys.stdout.flush()
        return
    Path(opts.output).write_text(out)
    if "s" not in opts.flags:
        n = len(out.encode())
        _err("  % Total    % Received % Xferd  Average Speed   Time    Time     Time  Current")
        _err("                                 Dload  Upload   Total   Spent    Left  Speed")
        _err(
            f"100 {n:>5}  100 {n:>5}    0     0  {n * 21:>5}      0 "
            "--:--:-- --:--:-- --:--:-- " + f"{n * 22:>5}"
        )


_BINARY = (".img", ".bin", ".hex", ".fw")


def _listener(env: Env, path: str) -> tuple[int, str]:
    if path.rstrip("/") != "/events":
        return 404, "not found, try /events\n"
    with env.session() as s:
        return 200, eventsvc.listener_page(s.tx)


def _repo(opts: _Opts, url, get, name: str = "sbx-fwrepo") -> int:
    """GET from the firmware repo or the monitoring box. Plain http on port 80."""
    host = url.hostname
    port = url.port or (443 if url.scheme == "https" else 80)
    if url.scheme == "https" or port != 80:
        msg = f"Failed to connect to {host} port {port} after 1 ms: Couldn't connect to server"
        return _fail(opts, 7, msg)
    method = (opts.method or ("POST" if opts.data else "GET")).upper()
    status, body = (
        (405, "Method Not Allowed\n") if method not in ("GET", "HEAD") else (get(url.path or "/"))
    )
    ctype = "application/octet-stream" if url.path.endswith(_BINARY) else "text/plain"
    if status == 404:
        ctype = "text/html"
    phrase = HTTPStatus(status).phrase
    head = [f"HTTP/1.1 {status} {phrase}", f"Server: {name}", f"Content-Type: {ctype}",
            f"Content-Length: {len(body.encode())}"]  # fmt: skip
    if "v" in opts.flags:
        ip = "192.0.2.50" if host in eventsvc.LISTENER_HOSTS else "192.0.2.200"
        _err(f"*   Trying {ip}:80...\n* Connected to {host} ({ip}) port 80")
        _err(f"> {method} {url.path or '/'} HTTP/1.1\n> Host: {host}\n>")
        for h in head:
            _err(f"< {h}")
        _err("<")
    if "f" in opts.flags and status >= 400:
        return _fail(opts, 22, f"The requested URL returned error: {status}")
    if ctype == "application/octet-stream" and not opts.output and sys.stdout.isatty():
        print(
            'Warning: Binary output can mess up your terminal. Use "--output -" to tell \n'
            'Warning: curl to output it to your terminal anyway, or consider "--output \n'
            'Warning: <FILE>" to save to a file.',
            file=sys.stderr,
        )
        return 23
    out = body if method == "GET" else ""
    if "i" in opts.flags:
        out = "\r\n".join([*head, "", out])
    _write(opts, out)
    return 0


_HEADER_NAMES = {"odata-version": "OData-Version", "www-authenticate": "WWW-Authenticate"}


def _title(name: str) -> str:
    low = name.lower()
    return _HEADER_NAMES.get(low) or "-".join(w.capitalize() for w in low.split("-"))


def _err(line: str) -> None:
    print(line, file=sys.stderr)
