"""Hermetic tests; no GitHub writes or network calls."""

from datetime import datetime, timezone
import json
import unittest

from discover_prs import DiscoveryError, admin_orgs, discover, search


def item(number, repository="outside/project", state="open"):
    return {"url": f"https://github.com/{repository}/pull/{number}",
            "repository": {"nameWithOwner": repository},
            "number": number, "title": f"PR {number}", "state": state,
            "updatedAt": "2026-10-01T00:00:00Z", "isDraft": False}


def fake_search(batch, calls=None):
    def run(command):
        if calls is not None:
            calls.append(command[command.index("--") + 1:])
        return json.dumps(batch)
    return run


class DiscoveryTests(unittest.TestCase):
    def test_only_open_prs_are_queried_and_returned(self):
        calls = []
        # A PR may close between search indexing and the response.
        result = discover("example-user", run=fake_search([item(1), item(5, state="closed")], calls))
        self.assertTrue(result["complete"])
        self.assertEqual([pr["number"] for pr in result["prs"]], [1])
        self.assertEqual(calls, [["-user:example-user"]])

    def test_search_uses_gh_search_prs_flags(self):
        commands = []

        def run(command):
            commands.append(command)
            return "[]"
        discover("example-user", run=run)
        command = commands[0]
        self.assertEqual(command[:2], ["search", "prs"])
        for flag in ("--author=example-user", "--state=open", "--limit=1000"):
            self.assertIn(flag, command)

    def test_scope_external_organizations_and_overrides(self):
        calls = []
        batch = [item(1), item(2, "EXAMPLE-USER/private"),
                 item(3, "team/owned"), item(4, "another/ignored")]
        result = discover("example-user", exclude_owners=["team"],
                          exclude_repos=["another/ignored"], run=fake_search(batch, calls),
                          now=datetime(2026, 10, 8, tzinfo=timezone.utc))
        self.assertTrue(result["complete"])
        self.assertEqual([pr["number"] for pr in result["prs"]], [1])
        self.assertEqual(result["excluded_in_fetched_results"], 3)
        self.assertEqual(calls, [["-user:example-user", "-repo:another/ignored"]])

    def test_organization_is_included_without_explicit_exclusion(self):
        result = discover("example-user", run=fake_search([item(1, "team/project")]))
        self.assertEqual(result["prs"][0]["repository"], "team/project")

    def test_administered_organizations_are_own_repositories(self):
        calls = []
        batch = [item(1), item(2, "Own-Org/site"), item(3, "member/project")]
        result = discover("example-user", own_orgs=["own-org", "Own-Org", "example-user"],
                          run=fake_search(batch, calls))
        self.assertTrue(result["complete"])
        self.assertEqual([pr["number"] for pr in result["prs"]], [1, 3])
        self.assertEqual(result["scope"]["own_admin_orgs"], ["Own-Org"])
        self.assertEqual(calls, [["-user:example-user", "-org:Own-Org"]])

    def test_admin_orgs_parses_gh_jq_lines(self):
        def run(command):
            self.assertIn("--paginate", command)
            return "zeta\nAlpha\n"
        self.assertEqual(admin_orgs(run), ["Alpha", "zeta"])

    def test_unknown_own_organizations_mark_discovery_incomplete(self):
        result = discover("example-user", run=fake_search([item(1, "maybe-own/site")]),
                          problems=["Could not list administered organizations"])
        self.assertFalse(result["complete"])
        self.assertEqual(result["problems"], ["Could not list administered organizations"])

    def test_search_cap_is_explicitly_incomplete(self):
        found, metadata = search("u", [], fake_search([item(i) for i in range(1000)]))
        self.assertEqual(len(found), 1000)
        self.assertFalse(metadata["complete"])
        self.assertTrue(any("Search cap" in problem for problem in metadata["problems"]))

    def test_api_failure_is_not_an_empty_success(self):
        def run(command):
            raise DiscoveryError("gh search prs exited 1")
        result = discover("example-user", run=run)
        self.assertFalse(result["complete"])
        self.assertEqual(result["searches"][0]["problems"], ["gh search prs exited 1"])

    def test_duplicates_are_collapsed(self):
        found, metadata = search("u", [], fake_search([item(1), item(1)]))
        self.assertEqual(len(found), 1)
        self.assertTrue(metadata["complete"])


if __name__ == "__main__":
    unittest.main()
