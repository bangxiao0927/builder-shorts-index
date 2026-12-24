#!/usr/bin/env python3
"""Build feed.json from entries/, adding `meta`. status.json remembers the days a link failed."""

import argparse
import datetime
import json
import os
import sys

import check

FAILED_DAYS = 3
MAX_ENTRIES = 1000  # what the app reads at most
MARKER = "builder-shorts.txt"


def _read(path):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write(path, value):
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=False)
        handle.write("\n")


def _lists(body, submitter):
    lines = body.decode("utf-8", "replace").lstrip("\ufeff").splitlines()
    return any(line.strip().removeprefix("@").lower() == submitter.lower() for line in lines)


def author_verified(net, entry):
    """True or False, or None when the site would not say."""
    project, submitter = entry["project"], entry["submitter"]
    if project["type"] == "source":
        return False
    repo = check.repo_of(project["url"]) if project["type"] == "repo" else None
    host, port, _, _ = check.check_https(project["url"])
    if repo:
        source, path = repo
        # Only on GitHub is the owner's name the same kind of name as the submitter's.
        if source == "github" and path.split("/")[0].lower() == submitter.lower():
            return True
        if source == "github":
            url = f"https://raw.githubusercontent.com/{path}/HEAD/{MARKER}"
        else:
            url = f"https://gitlab.com/{path}/-/raw/HEAD/{MARKER}"
    else:
        authority = f"[{host}]" if ":" in host else host
        url = f"https://{authority}{'' if port == 443 else f':{port}'}/.well-known/{MARKER}"
    try:
        status, body, final = net.get(url)
        # A redirect to another site does not speak for this one.
        if check.check_https(final)[0] != check.check_https(url)[0]:
            return False
    except (check.Refused, check.Unreachable, ValueError):
        return None
    if status == 200:
        return _lists(body, submitter)
    return False if status in (401, 404, 410) else None


def build(root, net, today):
    """(feed, status, messages). `net` None: nothing is asked and what is known is kept."""
    entries, errors = check.load_entries(root)
    messages = [f"left out: {name}: {message}" for name, message in errors]
    old_feed = _read(os.path.join(root, "feed.json"))
    old_entries = {e["id"]: e for e in old_feed.get("entries", [])}
    old_links = _read(os.path.join(root, "status.json")).get("links", {})
    links, out = {}, []

    newest = sorted(entries.values(), key=lambda e: e["id"])
    newest.sort(key=lambda e: e["added_at"], reverse=True)
    for entry in newest[:MAX_ENTRIES]:
        ident, url = entry["id"], entry["project"]["url"]
        old = old_entries.get(ident, {})
        same_link = old.get("project", {}).get("url") == url
        meta = dict(old.get("meta", {})) if same_link else {}
        if old.get("submitter") != entry["submitter"]:
            meta.pop("author_verified", None)
        if [v["id"] for v in old.get("videos", [])[:1]] != [entry["videos"][0]["id"]]:
            meta.pop("video_author", None)
        link = old_links.get(ident, {})
        failed = list(link.get("failed_days", [])) if link.get("url") == url else []

        if net is not None:
            state, message, facts = check.check_project(net, entry["project"])
            if state == "ok":
                for key in ("stars", "license", "repo_archived"):
                    meta.pop(key, None)
                meta.update(facts, link_ok=True)
                failed = []
            elif state == "fail":
                if today not in failed:
                    failed = (failed + [today])[-FAILED_DAYS:]
                if len(failed) >= FAILED_DAYS:
                    meta["link_ok"] = False
                messages.append(f"link failed: {ident}: {message} (day {len(failed)})")
            else:
                messages.append(f"needs manual review: {ident}: project: {message}")
            if state != "unknown":
                meta["checked_at"] = today
            verified = author_verified(net, entry)
            if verified is not None:
                meta["author_verified"] = verified
            state, message, author = check.check_video(net, entry["videos"][0])
            if author:
                meta["video_author"] = author
            if state != "ok":
                label = "video failed" if state == "fail" else "needs manual review"
                messages.append(f"{label}: {ident}: videos: {message}")

        if failed:
            links[ident] = {"url": url, "failed_days": failed}
        out.append({**entry, "meta": meta} if meta else dict(entry))

    unchanged = old_feed.get("entries") == out and old_feed.get("updated_at")
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    feed = {"schema": 1, "updated_at": old_feed["updated_at"] if unchanged else now, "entries": out}
    return feed, {"schema": 1, "links": links}, messages


def main(argv=None, net=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=os.path.dirname(os.path.abspath(__file__)))
    parser.add_argument("--offline", action="store_true", help="do not ask any site")
    args = parser.parse_args(argv)
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    feed, status, messages = build(args.root, None if args.offline else net or check.Net(), today)
    for message in messages:
        print(check.printable(message))
    if not feed["entries"]:
        # The app ignores an empty feed; do not replace a good one with it.
        print("error: no good entry, nothing written")
        return 1
    _write(os.path.join(args.root, "feed.json"), feed)
    _write(os.path.join(args.root, "status.json"), status)
    print(f"feed.json: {len(feed['entries'])} entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
