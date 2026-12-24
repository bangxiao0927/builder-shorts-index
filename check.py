#!/usr/bin/env python3
"""Check the submissions in entries/*.json. Standard library only.

The rules are those of the app (crates/ds-shorts: entry.rs, link.rs, online.rs) and cases.json holds
the shared examples. Files under the checked root are data only: nothing in them is run.
"""

import argparse
import datetime
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import sys
import unicodedata
from urllib.parse import quote, urlencode, urljoin

MAX_URL = 2048
MAX_TITLE = 60
MAX_SUMMARY = 200
MAX_LICENSE = 100
MAX_SECONDS = 180
MAX_FILE = 64 * 1024
MAX_BODY = 1024 * 1024
MAX_REDIRECTS = 5
TIMEOUT_S = 10
USER_AGENT = "builder-shorts-index"
# The characters Rust calls white space (str.isspace() also counts U+001C..U+001F).
WHITE_SPACE = "\t\n\x0b\x0c\r \x85\xa0\u1680" + "".join(map(chr, range(0x2000, 0x200B))) + "\u2028\u2029\u202f\u205f\u3000"

# ---------------------------------------------------------------- addresses

_V4_NON_PUBLIC = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
    "192.0.0.0/16", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
    "224.0.0.0/4", "240.0.0.0/4")]
_V6_NON_PUBLIC = [ipaddress.ip_network(n) for n in (
    "::/96", "64:ff9b:1::/48", "100::/64", "fc00::/7", "fe80::/10", "fec0::/10", "ff00::/8",
    "2001:db8::/32")]


def is_non_public(ip):
    if ip.version == 4:
        return any(ip in net for net in _V4_NON_PUBLIC)
    if ip.ipv4_mapped is not None:
        return is_non_public(ip.ipv4_mapped)
    if any(ip in net for net in _V6_NON_PUBLIC):
        return True
    number = int(ip)
    if ip in ipaddress.ip_network("64:ff9b::/96"):
        return is_non_public(ipaddress.IPv4Address(number & 0xFFFFFFFF))
    if number >> 112 == 0x2002:
        return is_non_public(ipaddress.IPv4Address((number >> 80) & 0xFFFFFFFF))
    return False


def name_is_local(host):
    host = host.rstrip(".").lower()
    return (host == "localhost"
            or host.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa"))
            or ("." not in host and ":" not in host))


def _ipv4_number(part):
    if part[:2].lower() == "0x":
        digits, base = part[2:], 16
    elif len(part) > 1 and part[0] == "0":
        digits, base = part[1:], 8
    else:
        digits, base = part, 10
    if not digits:
        return 0
    allowed = "0123456789abcdef"[:base]
    if any(c not in allowed for c in digits.lower()):
        raise ValueError(part)
    return int(digits, base)


def _ipv4_host(host):
    """The IPv4 address a browser reads `host` as, None for a name, ValueError when it is neither."""
    parts = host.split(".")
    if len(parts) > 1 and parts[-1] == "":
        parts.pop()
    if not re.fullmatch(r"[0-9]+|0[xX][0-9a-fA-F]*", parts[-1]):
        return None
    numbers = [_ipv4_number(p) for p in parts]
    if len(numbers) > 4 or any(n > 255 for n in numbers[:-1]) or numbers[-1] >= 256 ** (5 - len(numbers)):
        raise ValueError(host)
    value = numbers[-1]
    for at, n in enumerate(numbers[:-1]):
        value += n << (8 * (3 - at))
    return ipaddress.IPv4Address(value)


def check_https(text):
    """(host, port, path, has_query_or_fragment) of an address that may be kept; ValueError says why not."""
    if len(text.encode("utf-8", "replace")) > MAX_URL:
        raise ValueError("the address is too long")
    if any(c in WHITE_SPACE or c == "\\" or unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in text):
        raise ValueError("the address has spaces or other characters it may not have")
    if not text.startswith("https://"):
        raise ValueError("the address must start with https://")
    rest = text[len("https://"):]
    end = next((at for at, c in enumerate(rest) if c in "/?#"), len(rest))
    authority, tail = rest[:end], rest[end:]
    userinfo, at, hostport = authority.rpartition("@")
    if userinfo not in ("", ":"):
        raise ValueError("the address may not carry a user name or password")
    match = re.fullmatch(r"(\[[^\]]*\]|[^:\[\]]*)(?::([0-9]*))?", hostport)
    if not match or not match.group(1):
        raise ValueError("that is not an address")
    host, port = match.group(1), int(match.group(2) or 443)
    if port > 65535:
        raise ValueError("that is not an address")
    try:
        if host.startswith("["):
            ip = ipaddress.IPv6Address(host[1:-1])
            host = str(ip)
        else:
            host = unicodedata.normalize("NFKC", host).replace("\u3002", ".").lower()
            if any(c in " #%/:<>?@[\\]^|" or ord(c) < 33 or ord(c) == 127 for c in host):
                raise ValueError(host)
            ip = _ipv4_host(host)
    except ValueError:
        raise ValueError("that is not an address") from None
    if (is_non_public(ip) if ip is not None else name_is_local(host)):
        raise ValueError("the address is not a public web site")
    if ip is not None and ip.version == 4:
        host = str(ip)
    path = re.split(r"[?#]", tail, maxsplit=1)[0]
    return host, port, path, "?" in tail or "#" in tail


def _normal_path(path):
    """The path with `.` and `..` segments resolved, as a browser reads it."""
    out = []
    segments = path.split("/")[1:]
    for at, segment in enumerate(segments):
        dots = segment.lower().replace("%2e", ".")
        if dots in (".", ".."):
            if dots == ".." and out:
                out.pop()
            if at == len(segments) - 1:
                out.append("")
        else:
            out.append(segment)
    return "/".join(out)


def repo_of(url):
    """("github" | "gitlab", path) when the address is exactly a repository's, else None."""
    try:
        host, port, path, extra = check_https(url)
    except ValueError:
        return None
    source = {"github.com": "github", "gitlab.com": "gitlab"}.get(host)
    if source is None or port != 443 or extra:
        return None
    segments = _normal_path(path).strip("/").split("/")
    if "" in segments:
        return None
    segments[-1] = segments[-1].removesuffix(".git")
    if source == "github":
        ok = (len(segments) == 2
              and re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", segments[0])
              and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", segments[1])
              and segments[1] not in (".", ".."))
    else:
        ok = len(segments) >= 2 and all(
            re.fullmatch(r"[A-Za-z0-9._][A-Za-z0-9._-]{0,254}", s) and s not in (".", "..") for s in segments)
    return (source, "/".join(segments)) if ok else None


# ---------------------------------------------------------------- one entry

def _valid_date(text):
    match = isinstance(text, str) and re.fullmatch(r"([0-9]{4})-([0-9]{2})-([0-9]{2})", text)
    if not match:
        return False
    year, month, day = map(int, match.groups())
    try:
        datetime.date(year or 2000, month, day)  # year 0 is a leap year, like 2000
    except ValueError:
        return False
    return True


def _video_id_ok(provider, ident):
    if provider == "youtube":
        return bool(re.fullmatch(r"[A-Za-z0-9_-]{11}", ident))
    if provider == "bilibili":
        return bool(re.fullmatch(r"BV[A-Za-z0-9]{10}", ident))
    return False


def _check_videos(value, add):
    if not isinstance(value, list) or not 1 <= len(value) <= 2:
        add("videos", "an entry needs one or two videos")
        return
    seen = set()
    for item in value:
        item = item if isinstance(item, dict) else {}
        provider, ident = item.get("provider"), item.get("id")
        if not (isinstance(provider, str) and isinstance(ident, str) and _video_id_ok(provider, ident)):
            add("videos", "a video needs a site (youtube or bilibili) and that site's video id")
            return
        if provider in seen:
            add("videos", "give at most one video per site")
            return
        seen.add(provider)


def _check_project(value, add):
    """(type, has_licence) of a project that is good on its own, else None."""
    if not isinstance(value, dict):
        add("project", "an entry needs a project link")
        return None
    good = True
    kind = value.get("type")
    if kind not in ("repo", "homepage", "source"):
        add("project", "the project type must be repo, homepage or source")
        good = False
    licence = value.get("license")
    if licence is not None and not (isinstance(licence, str) and len(licence) <= MAX_LICENSE):
        add("project", f"the licence may have at most {MAX_LICENSE} characters")
        good = False
    url = value.get("url")
    url = url if isinstance(url, str) else ""
    try:
        check_https(url)
        if kind == "repo" and repo_of(url) is None:
            add("project", "a repo link must be a repository on github.com or gitlab.com")
            good = False
    except ValueError as error:
        add("project", str(error))
        good = False
    return (kind, bool(licence and licence.strip(WHITE_SPACE))) if good else None


def validate(entry):
    """Every broken rule of one submission, as (field, message) pairs."""
    if not isinstance(entry, dict):
        return [("id", "an entry must be a JSON object")]
    issues = []

    def add(field, message):
        issues.append((field, message))

    def text(name):
        value = entry.get(name)
        return value if isinstance(value, str) else None

    ident = text("id")
    if ident is None or not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,79}", ident):
        add("id", "the id must be 3 to 80 lower-case letters, digits and dashes")
    _check_videos(entry.get("videos"), add)
    for name, allowed in (("kind", ("intro", "news", "explainer")), ("field", ("tech", "ai", "mech")),
                          ("openness", ("open", "closed", "none")), ("language", ("zh", "en")),
                          ("relation", ("author", "third_party"))):
        if text(name) not in allowed:
            add(name, f"{name} must be one of: {', '.join(allowed)}")
    title = text("title")
    if title is None or not title.strip(WHITE_SPACE) or len(title) > MAX_TITLE:
        add("title", f"the title needs 1 to {MAX_TITLE} characters")
    if "summary" in entry and (text("summary") is None or len(text("summary")) > MAX_SUMMARY):
        add("summary", f"the summary may have at most {MAX_SUMMARY} characters")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", text("submitter") or ""):
        add("submitter", "the submitter must be a GitHub user name")
    if not _valid_date(entry.get("added_at")):
        add("added_at", "added_at must be a date as YYYY-MM-DD")
    if "orientation" in entry and text("orientation") not in ("portrait", "landscape"):
        add("orientation", "orientation must be portrait or landscape")
    project = _check_project(entry.get("project"), add)

    openness = text("openness")
    if openness == "none" and text("kind") == "intro":
        add("openness", "only news and explainers may have no project of their own")
    if openness in ("open", "closed", "none") and project is not None:
        kind, has_licence = project
        if openness == "none" and kind != "source":
            add("project", "with no project, the link must be a source")
        elif openness != "none" and kind == "source":
            add("project", "a source link is only for entries with no project")
        elif openness == "open" and kind == "homepage" and not has_licence:
            add("project", "an open project with a website needs its licence")
        elif openness == "closed" and kind == "repo":
            add("project", "a closed project needs its website, not a repository")
    if "meta" in entry:
        add("meta", "meta is written by the index, not by a submission")
    return issues


# ---------------------------------------------------------------- the entries folder

def _refuse_constant(name):
    raise ValueError(f"{name} is not JSON")


def read_json(path):
    """The JSON value of a small regular file; ValueError says why it cannot be read."""
    if os.path.islink(path) or not os.path.isfile(path):
        raise ValueError("not a regular file")
    with open(path, "rb") as handle:
        data = handle.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError(f"larger than {MAX_FILE} bytes")
    try:
        value = json.loads(data.decode("utf-8"), parse_constant=_refuse_constant)
        json.dumps(value, ensure_ascii=False).encode("utf-8")  # no lone surrogates
    except (ValueError, RecursionError) as error:
        raise ValueError(f"not valid UTF-8 JSON ({type(error).__name__})") from None
    return value


def load_entries(root):
    """(entries, errors): the good entries as {file name: entry}, and (file name, message) pairs."""
    folder = os.path.join(root, "entries")
    entries, errors, ids, videos = {}, [], {}, {}
    if os.path.islink(folder):
        return entries, [("entries", "must be a folder, not a link")]
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if name == ".gitkeep":
            continue
        if not name.endswith(".json"):
            errors.append((name, "only <id>.json files belong in entries/"))
            continue
        try:
            entry = read_json(os.path.join(folder, name))
        except (OSError, ValueError) as error:
            errors.append((name, str(error)))
            continue
        found = [(name, f"{field}: {message}") for field, message in validate(entry)]
        if not found:
            if name != entry["id"] + ".json":
                found.append((name, f"id: the file must be named {entry['id']}.json"))
            if entry["id"] in ids:
                found.append((name, f"id: already used by {ids[entry['id']]}"))
            for video in entry["videos"]:
                other = videos.get((video["provider"], video["id"]))
                if other:
                    found.append((name, f"videos: {video['provider']} {video['id']} is already in {other}"))
        if found:
            errors.extend(found)
            continue
        ids[entry["id"]] = name
        for video in entry["videos"]:
            videos[(video["provider"], video["id"])] = name
        entries[name] = entry
    return entries, errors


# ---------------------------------------------------------------- the network

class Refused(Exception):
    """The address may not be asked (not https, not public, too many redirects)."""


class Unreachable(Exception):
    """The site did not answer."""


class _PinnedConnection(http.client.HTTPSConnection):
    """HTTPS to an address that was already checked, so the name cannot resolve elsewhere in between."""

    def __init__(self, host, port, address):
        super().__init__(host, port, timeout=TIMEOUT_S, context=ssl.create_default_context())
        self._address = address

    def connect(self):
        sock = socket.create_connection((self._address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class Net:
    """GET over https to public addresses only; every redirect hop is checked like the first."""

    def get(self, url, headers=None, body=True):
        """(status, body, final url)."""
        headers = dict(headers or {})
        first_host = None
        for _ in range(MAX_REDIRECTS + 1):
            try:
                host, port, _, _ = check_https(url)
                ascii_host = host if ":" in host else host.encode("idna").decode("ascii")
            except (ValueError, UnicodeError) as error:
                raise Refused(str(error)) from None
            first_host = first_host or host
            if host != first_host:
                headers.pop("Authorization", None)
            try:
                found = socket.getaddrinfo(ascii_host, port, type=socket.SOCK_STREAM)
            except OSError:
                raise Unreachable(f"{ascii_host} could not be resolved") from None
            addresses = [item[4][0] for item in found]
            if not addresses or any(is_non_public(ipaddress.ip_address(a.split("%")[0])) for a in addresses):
                raise Refused(f"{ascii_host} is at a local or private network address")
            target = url.split("#")[0][len("https://"):]
            at = next((i for i, c in enumerate(target) if c in "/?"), len(target))
            target = target[at:] if target[at:].startswith("/") else "/" + target[at:]
            connection = _PinnedConnection(ascii_host, port, addresses[0])
            try:
                connection.request("GET", quote(target, safe="/?&=%:@+,;!$'()*-._~[]"),
                                   headers={"User-Agent": USER_AGENT, "Accept": "*/*", **headers})
                reply = connection.getresponse()
                location = reply.getheader("Location")
                if reply.status in (301, 302, 303, 307, 308) and location:
                    url = urljoin(url, location)
                    continue
                data = reply.read(MAX_BODY + 1)[:MAX_BODY] if body else b""
                return reply.status, data, url
            except (OSError, http.client.HTTPException, ValueError) as error:
                raise Unreachable(f"the request failed ({type(error).__name__})") from None
            finally:
                connection.close()
        raise Refused("too many redirects")


# ---------------------------------------------------------------- the online checks
# A state is "ok", "fail", or "unknown" (the site would not say: a person has to look).

# Statuses that say "not now", not "no".
NOT_NOW = (403, 412, 429, 503)


def _get_json(net, url, headers=None):
    """(state, message, value)."""
    try:
        status, body, _ = net.get(url, headers)
    except (Refused, Unreachable) as error:
        return "unknown", str(error), None
    if status != 200:
        state = "fail" if status in (400, 401, 404, 410) else "unknown"
        return state, f"the site answered {status}", None
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        return "unknown", "the answer is not the JSON expected", None
    return "ok", "", value


def _dict(value):
    return value if isinstance(value, dict) else {}


def _text(value, limit):
    return value[:limit] if isinstance(value, str) else ""


def check_video(net, video):
    """(state, message, author)."""
    if video["provider"] == "youtube":
        query = urlencode({"url": f"https://www.youtube.com/shorts/{video['id']}", "format": "json"})
        state, message, data = _get_json(net, f"https://www.youtube.com/oembed?{query}")
        if state == "fail":
            message = f"the video does not exist or may not be embedded ({message})"
        return state, message, _text(_dict(data).get("author_name"), 100)
    state, message, data = _get_json(
        net, f"https://api.bilibili.com/x/web-interface/view?bvid={video['id']}")
    if state != "ok":
        return state, message, ""
    code = data.get("code")
    if code != 0:
        # -400 bad id, -404 none, -403 no right to see it, 62002/62004 hidden; others are limits.
        state = "fail" if code in (-400, -404, -403, 62002, 62004) else "unknown"
        return state, f"Bilibili answered code {code}", ""
    data = _dict(data.get("data"))
    author = _text(_dict(data.get("owner")).get("name"), 100)
    duration = data.get("duration")
    if isinstance(duration, int) and duration > MAX_SECONDS:
        return "fail", f"the video is longer than {MAX_SECONDS} seconds", author
    return "ok", "", author


def _repo_facts(net, source, path):
    if source == "github":
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        token = os.environ.get("GITHUB_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        state, message, data = _get_json(net, f"https://api.github.com/repos/{path}", headers)
    else:
        url = f"https://gitlab.com/api/v4/projects/{quote(path, safe='')}?license=true"
        state, message, data = _get_json(net, url)
    if state != "ok":
        return state, message, {}
    licence = _dict(data.get("license"))
    name = licence.get("spdx_id") if source == "github" else None
    if not name or name == "NOASSERTION":
        name = licence.get("name")
    stars = data.get("stargazers_count" if source == "github" else "star_count")
    facts = {"repo_archived": data.get("archived") is True}
    if isinstance(stars, int) and stars >= 0:
        facts["stars"] = stars
    if _text(name, MAX_LICENSE):
        facts["license"] = _text(name, MAX_LICENSE)
    return "ok", "", facts


def check_project(net, project):
    """(state, message, repository facts)."""
    if project["type"] == "repo":
        state, message, facts = _repo_facts(net, *repo_of(project["url"]))
        if state == "fail":
            message = f"the repository was not found ({message})"
        return state, message, facts
    try:
        status, _, _ = net.get(project["url"], {"Accept": "text/html,*/*;q=0.1"}, body=False)
    except (Refused, Unreachable) as error:
        return "fail", str(error), {}
    if 200 <= status < 300:
        return "ok", "", {}
    state = "unknown" if status in (403, 429, 503) else "fail"
    return state, f"the site answered {status}", {}


def check_online(net, entries):
    """(errors, reviews) for {file name: entry}."""
    errors, reviews = [], []
    for name, entry in entries.items():
        results = [("videos", check_video(net, video)) for video in entry["videos"]]
        results.append(("project", check_project(net, entry["project"])))
        for field, (state, message, _) in results:
            if state == "fail":
                errors.append((name, f"{field}: {message}"))
            elif state == "unknown":
                reviews.append((name, f"{field}: {message}"))
    return errors, reviews


# ---------------------------------------------------------------- the command

def printable(text):
    """One line with no control characters: file names come from the pull request."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def main(argv=None, net=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=os.path.dirname(os.path.abspath(__file__)),
                        help="the folder that holds entries/")
    parser.add_argument("--offline", action="store_true", help="do not ask any site")
    parser.add_argument("--changed", metavar="FILE",
                        help="NUL-separated paths a pull request changes: nothing outside entries/ is "
                             "allowed, and only the changed entries are asked about online")
    parser.add_argument("--author", help="who opened the pull request")
    args = parser.parse_args(argv)

    entries, errors = load_entries(args.root)
    reviews, chosen = [], entries
    if args.changed:
        with open(args.changed, "rb") as handle:
            paths = [p.decode("utf-8", "replace") for p in handle.read().split(b"\0") if p]
        errors += [(p, "a submission may only change files in entries/")
                   for p in paths if not p.startswith("entries/")]
        chosen = {n: e for n, e in entries.items() if f"entries/{n}" in paths}
        # An entry that names the repository's owner is shown as verified, so nobody may name another person.
        for name, entry in chosen.items():
            if args.author and entry["submitter"].lower() != args.author.lower():
                errors.append((name, f"submitter: must be the account that opens this pull request "
                                     f"({args.author}), not {entry['submitter']}"))
    if not args.offline:
        online_errors, online_reviews = check_online(net or Net(), chosen)
        errors += online_errors
        reviews += online_reviews

    for name, message in reviews:
        print(printable(f"needs manual review: {name}: {message}"))
    for name, message in errors:
        print(printable(f"error: {name}: {message}"))
    print(f"{len(entries)} good entries, {len(errors)} errors, {len(reviews)} for manual review")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
