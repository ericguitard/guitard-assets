import copy
import base64
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from verify_dependency_update import ManualReview, NoRedirect, main, validate_run, validate_update

REPOSITORY = "ericguitard/example"
SHA = "a" * 40


class MergePolicyTests(unittest.TestCase):
    def setUp(self):
        self.event = {"repository": {"full_name": REPOSITORY}, "workflow_run": {
            "status": "completed", "conclusion": "success", "event": "pull_request",
            "actor": {"login": "dependabot[bot]"}, "triggering_actor": {"login": "dependabot[bot]"},
            "head_repository": {"full_name": REPOSITORY}, "path": ".github/workflows/validate.yml",
            "head_sha": SHA, "pull_requests": [{"number": 1}]}}
        self.pr = {"number": 1, "state": "open", "draft": False, "user": {"login": "dependabot[bot]"},
            "base": {"ref": "main", "repo": {"full_name": REPOSITORY}},
            "head": {"repo": {"full_name": REPOSITORY}, "sha": SHA, "ref": "dependabot/npm_and_yarn/npm-security-updates-123"},
            "mergeable": True, "mergeable_state": "clean", "changed_files": 2, "commits": 1}
        self.files = [{"filename": p, "status": "modified"} for p in ["package.json", "package-lock.json"]]
        self.commits = [{"sha": SHA, "author": {"login": "dependabot[bot]"}, "commit": {"verification": {"verified": True}}}]
        self.before = {"scripts": {"build": "node build.mjs"}, "devDependencies": {"tool": "1.2.3"}}
        self.after = copy.deepcopy(self.before)
        self.after["devDependencies"]["tool"] = "1.2.4"

    def validate(self):
        validate_run(self.event, REPOSITORY, ".github/workflows/validate.yml")
        validate_update(REPOSITORY, 1, SHA, self.pr, self.files, self.commits, self.before, self.after, "package-lock.json")

    def test_verified_dependency_patch_is_allowed(self):
        self.validate()

    def test_lockfile_only_update_is_allowed(self):
        self.after = copy.deepcopy(self.before)
        self.files = self.files[1:]
        self.pr["changed_files"] = 1
        self.validate()

    def test_workflow_source_and_agent_instruction_changes_are_rejected(self):
        for path in [".github/workflows/deploy.yml", "AGENTS.md", ".github/copilot-instructions.md", "worker/index.ts", "scripts/build.mjs", "../package.json", "package.json\nAGENTS.md"]:
            with self.subTest(path=path):
                self.files[0]["filename"] = path
                with self.assertRaises(ManualReview):
                    self.validate()

    def test_install_script_and_override_injection_are_rejected(self):
        for field, value in [("scripts", {"postinstall": "malicious command"}), ("overrides", {"tool": "https://untrusted.invalid/tool"}), ("publishConfig", {"registry": "https://untrusted.invalid"})]:
            with self.subTest(field=field):
                candidate = copy.deepcopy(self.after)
                candidate[field] = value
                with self.assertRaises(ManualReview):
                    validate_update(REPOSITORY, 1, SHA, self.pr, self.files, self.commits, self.before, candidate, "package-lock.json")

    def test_new_dependency_sources_and_breaking_versions_are_rejected(self):
        for version in ["2.0.0", "1.2.2", "*", "git+https://untrusted.invalid/a", "file:payload", "https://untrusted.invalid/a", "npm:other@1.2.4", "1.2.4-beta", "^1.2.4"]:
            with self.subTest(version=version):
                self.after["devDependencies"]["tool"] = version
                with self.assertRaises(ManualReview):
                    self.validate()

    def test_human_or_agent_commits_and_unverified_signatures_are_rejected(self):
        for author, verified in [("ericguitard", True), ("copilot[bot]", True), ("dependabot[bot]", False)]:
            self.commits[0]["author"]["login"] = author
            self.commits[0]["commit"]["verification"]["verified"] = verified
            with self.assertRaises(ManualReview):
                self.validate()

    def test_forks_stale_heads_and_failed_checks_are_rejected(self):
        for key, value in [("sha", "b" * 40), ("repo", {"full_name": "attacker/example"})]:
            original = copy.deepcopy(self.pr["head"])
            self.pr["head"][key] = value
            with self.assertRaises(ManualReview):
                self.validate()
            self.pr["head"] = original
        self.pr["mergeable_state"] = "blocked"
        with self.assertRaises(ManualReview):
            self.validate()

    def test_workflow_updates_cannot_use_auto_merge(self):
        self.pr["head"]["ref"] = "dependabot/github_actions/github-actions-minor-and-patch-123"
        with self.assertRaises(ManualReview):
            self.validate()

    def test_incomplete_file_or_commit_lists_are_rejected(self):
        self.pr["changed_files"] = 101
        with self.assertRaises(ManualReview):
            self.validate()
        self.pr["changed_files"] = 2
        self.pr["commits"] = 101
        with self.assertRaises(ManualReview):
            self.validate()

    def test_renames_additions_and_removals_are_rejected(self):
        for status in ["renamed", "added", "removed"]:
            self.files[0]["status"] = status
            with self.assertRaises(ManualReview):
                self.validate()

    def test_untrusted_or_ambiguous_workflow_runs_are_rejected(self):
        for key, value in [("conclusion", "failure"), ("event", "pull_request_target"), ("triggering_actor", {"login": "copilot[bot]"}), ("head_repository", {"full_name": "attacker/example"}), ("path", ".github/workflows/fake.yml"), ("pull_requests", [{"number": 1}, {"number": 2}]), ("head_sha", "$(malicious command)")]:
            event = copy.deepcopy(self.event)
            event["workflow_run"][key] = value
            with self.assertRaises(ManualReview):
                validate_run(event, REPOSITORY, ".github/workflows/validate.yml")

    def test_new_or_removed_dependency_requires_review(self):
        self.after["devDependencies"]["payload"] = "1.0.0"
        with self.assertRaises(ManualReview):
            self.validate()

    def test_api_redirects_cannot_forward_credentials(self):
        with self.assertRaises(ManualReview):
            NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://untrusted.invalid")

    def test_untrusted_events_fail_closed_without_network_or_merge_outputs(self):
        for event in [{}, {"repository": {"full_name": "attacker/example"}}, self.event]:
            candidate = copy.deepcopy(event)
            if "workflow_run" in candidate:
                candidate["workflow_run"]["triggering_actor"]["login"] = "copilot[bot]"
            with tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "outputs"
                payload = Path(directory) / "event.json"
                payload.write_text(json.dumps(candidate), encoding="utf-8")
                env = {"GITHUB_OUTPUT": str(output), "GITHUB_EVENT_PATH": str(payload), "GITHUB_REPOSITORY": REPOSITORY, "EXPECTED_WORKFLOW_PATH": ".github/workflows/validate.yml"}
                with patch.dict(os.environ, env), patch("urllib.request.build_opener") as network, contextlib.redirect_stdout(io.StringIO()):
                    main()
                network.assert_not_called()
                self.assertEqual(output.read_text(encoding="utf-8"), "eligible=false\n")

    def test_verified_api_metadata_produces_only_exact_merge_identifiers(self):
        self.pr["base"]["sha"] = "b" * 40
        responses = {
            "/pulls/1": self.pr,
            "/pulls/1/files?per_page=100": self.files,
            "/pulls/1/commits?per_page=100": self.commits,
        }
        for sha, manifest in [("b" * 40, self.before), (SHA, self.after)]:
            responses["/contents/package.json?ref=" + sha] = {"type": "file", "encoding": "base64", "content": base64.b64encode(json.dumps(manifest).encode()).decode()}

        def respond(request, timeout):
            prefix = "https://api.github.com/repos/" + REPOSITORY
            self.assertTrue(request.full_url.startswith(prefix))
            self.assertEqual(timeout, 20)
            return io.StringIO(json.dumps(responses[request.full_url[len(prefix):]]))

        with tempfile.TemporaryDirectory() as directory:
            output, payload = Path(directory) / "outputs", Path(directory) / "event.json"
            payload.write_text(json.dumps(self.event), encoding="utf-8")
            env = {"GITHUB_OUTPUT": str(output), "GITHUB_EVENT_PATH": str(payload), "GITHUB_REPOSITORY": REPOSITORY, "EXPECTED_WORKFLOW_PATH": ".github/workflows/validate.yml", "DEPENDENCY_LOCKFILE": "package-lock.json", "GH_TOKEN": "synthetic-fixture"}
            with patch.dict(os.environ, env), patch("urllib.request.build_opener") as network:
                network.return_value.open.side_effect = respond
                main()
            self.assertEqual(output.read_text(encoding="utf-8"), f"eligible=false\neligible=true\npr_number=1\nhead_sha={SHA}\n")


if __name__ == "__main__":
    unittest.main()
