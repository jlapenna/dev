#!/usr/bin/env python3
"""Read-only discovery of open GitHub PRs using the installed gh identity."""

import argparse
from datetime import datetime, timezone
import json
import re
import subprocess
import sys

SEARCH_CAP = 1000  # GitHub search exposes at most 1,000 results.
FIELDS = "repository,number,title,url,state,updatedAt,isDraft"


class DiscoveryError(Exception):
    pass


def gh(args):
    try:
        result = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DiscoveryError(f"GitHub request failed: {type(exc).__name__}") from exc
    if result.returncode:
        # Do not echo arbitrary CLI output, which can include credential details.
        raise DiscoveryError(f"gh {args[0]} {args[1]} exited {result.returncode}")
    return result.stdout


def search(author, exclusions, run=gh):
    """Open PRs by author through `gh search prs`, which paginates itself."""
    command = ["search", "prs", f"--author={author}", "--state=open",
               f"--limit={SEARCH_CAP}", "--sort=updated", f"--json={FIELDS}",
               "--", *exclusions]
    metadata = {"query": " ".join(command[2:]), "problems": []}
    try:
        items = json.loads(run(command))
    except DiscoveryError as exc:
        items = []
        metadata["problems"].append(str(exc))
    except json.JSONDecodeError:
        items = []
        metadata["problems"].append("Invalid JSON from gh search prs")
    if len(items) >= SEARCH_CAP:
        metadata["problems"].append(
            f"Search cap: {len(items)} results reached GitHub's 1,000-result limit")
    unique = {item["url"]: item for item in items}
    metadata.update(fetched=len(unique), complete=not metadata["problems"])
    return list(unique.values()), metadata


def admin_orgs(run=gh):
    """Organizations the authenticated user administers; their repos are the user's own."""
    out = run(["api", "--paginate", "user/memberships/orgs?state=active",
               "--jq", '.[] | select(.role == "admin") | .organization.login'])
    return sorted(out.split(), key=str.casefold)


def discover(author, exclude_owners=(), exclude_repos=(), run=gh, now=None,
             own_orgs=(), problems=()):
    now = now or datetime.now(timezone.utc)
    own = sorted({org.casefold(): org for org in own_orgs
                  if org.casefold() != author.casefold()}.values(), key=str.casefold)
    owners = {author.casefold(), *(owner.casefold() for owner in exclude_owners),
              *(org.casefold() for org in own)}
    repos = {repo.casefold() for repo in exclude_repos}
    # Exclude the author's own accounts in the query, not only after fetching:
    # a busy personal portfolio can otherwise hide upstream results behind the cap.
    exclusions = ([f"-user:{author}"] + [f"-org:{org}" for org in own]
                  + [f"-repo:{repo}" for repo in sorted(repos)])
    items, metadata = search(author, exclusions, run)
    found, excluded = {}, set()
    for item in items:
        if item["state"] != "open":
            continue
        # repository is the base repository, never the contributor fork.
        repository = item["repository"]["nameWithOwner"]
        if repository.split("/", 1)[0].casefold() in owners or repository.casefold() in repos:
            excluded.add(item["url"])
            continue
        found[item["url"]] = {
            "repository": repository, "number": item["number"],
            "title": item["title"], "url": item["url"],
            "search_state": item["state"], "updated_at": item["updatedAt"],
            "draft": item.get("isDraft"),
        }
    return {"checked_at": now.isoformat(), "author": author,
            "scope": {"open": "all", "own_admin_orgs": own,
                      "excluded_owners": sorted(owners), "excluded_repos": sorted(repos)},
            "complete": metadata["complete"] and not problems,
            "problems": list(problems),
            "searches": [metadata], "excluded_in_fetched_results": len(excluded),
            "prs": sorted(found.values(), key=lambda pr: pr["updated_at"], reverse=True)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--author", help="Default: the normal gh login")
    parser.add_argument("--exclude-owner", action="append", default=[])
    parser.add_argument("--exclude-repo", action="append", default=[])
    parser.add_argument("--include-admin-orgs", action="store_true",
                        help="Treat organizations you administer as external")
    args = parser.parse_args()
    try:
        author = args.author or gh(["api", "user", "--jq", ".login"]).strip()
        if not re.fullmatch(r"[A-Za-z0-9-]+", author):
            parser.error("--author must be a GitHub login, not a search expression")
        if any(not re.fullmatch(r"[A-Za-z0-9-]+", owner) for owner in args.exclude_owner):
            parser.error("--exclude-owner must be a GitHub owner name")
        if any(not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo)
               for repo in args.exclude_repo):
            parser.error("--exclude-repo must be owner/repository")
        own, problems = [], []
        if not args.include_admin_orgs and not args.author:
            try:
                own = admin_orgs()
            except DiscoveryError as exc:
                # Without membership data, own organizations may appear as external.
                problems.append(f"Could not list administered organizations: {exc}")
        report = discover(author, args.exclude_owner, args.exclude_repo,
                          own_orgs=own, problems=problems)
    except (DiscoveryError, KeyError, TypeError) as exc:
        print(json.dumps({"complete": False, "error": str(exc)}))
        return 1
    print(json.dumps(report, indent=2))
    return 0 if report["complete"] else 2


if __name__ == "__main__":
    sys.exit(main())
