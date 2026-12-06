"""Fail closed before a privileged workflow can merge dependency-only updates."""
import base64
import json
import os
import re
import sys
import urllib.request
from pathlib import Path


class ManualReview(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise ManualReview(reason)


def validate_run(event, repository, workflow_path):
    run = event["workflow_run"]
    require(event["repository"]["full_name"] == repository, "Repository mismatch.")
    require(run["status"] == "completed" and run["conclusion"] == "success", "Validation has not succeeded.")
    require(run["event"] == "pull_request", "Only pull request validation is eligible.")
    require(run["actor"]["login"] == "dependabot[bot]" and run["triggering_actor"]["login"] == "dependabot[bot]", "A human or another agent changed or reran this update.")
    require(run["head_repository"]["full_name"] == repository, "Fork updates require review.")
    require(run["path"] == workflow_path, "Unexpected validation workflow.")
    require(re.fullmatch(r"[0-9a-f]{40}", run["head_sha"]) is not None, "Invalid commit identifier.")
    require(len(run["pull_requests"]) == 1, "Ambiguous pull request association.")
    number = run["pull_requests"][0]["number"]
    require(type(number) is int and number > 0, "Invalid pull request number.")
    return number, run["head_sha"]


def validate_update(repository, number, sha, pr, files, commits, before, after, lockfile):
    require(pr["number"] == number and pr["state"] == "open" and not pr["draft"], "Pull request is not open and ready.")
    require(pr["user"]["login"] == "dependabot[bot]", "Only Dependabot updates are eligible.")
    require(pr["base"]["ref"] == "main" and pr["base"]["repo"]["full_name"] == repository, "Unexpected merge target.")
    require(pr["head"]["repo"]["full_name"] == repository and pr["head"]["sha"] == sha, "Head changed or belongs to a fork.")
    require(re.fullmatch(r"dependabot/npm_and_yarn/(?:npm-minor-and-patch|npm-security-updates)-[A-Za-z0-9._-]+", pr["head"]["ref"]) is not None, "This update needs manual review.")
    require(pr["mergeable"] is True and pr["mergeable_state"] == "clean", "Merge policies or checks are not satisfied.")
    require(0 < len(files) == pr["changed_files"] <= 100, "Incomplete changed-file list.")
    require(all(f["filename"] in {"package.json", lockfile} and f["status"] == "modified" and "previous_filename" not in f for f in files), "Only existing manifests and lockfiles may merge automatically.")
    require(0 < len(commits) == pr["commits"] <= 100 and commits[-1]["sha"] == sha, "Incomplete commit list.")
    require(all(c["author"] and c["author"]["login"] == "dependabot[bot]" and c["commit"]["verification"]["verified"] is True for c in commits), "Every commit must be verified and authored by Dependabot.")
    sections = {"dependencies", "devDependencies", "optionalDependencies"}
    require({k: v for k, v in before.items() if k not in sections} == {k: v for k, v in after.items() if k not in sections}, "Scripts, settings, overrides, and other manifest fields require review.")
    for section in sections:
        old, new = before.get(section, {}), after.get(section, {})
        require(type(old) is dict and type(new) is dict and old.keys() == new.keys(), "Adding or removing dependencies requires review.")
        for name, value in new.items():
            if value == old[name]:
                continue
            prior = re.fullmatch(r"([~^]?)(\d+)\.(\d+)\.(\d+)", old[name])
            updated = re.fullmatch(r"([~^]?)(\d+)\.(\d+)\.(\d+)", value)
            require(prior is not None and updated is not None, "New dependency sources, aliases, or prereleases require review.")
            a, b = tuple(map(int, prior.groups()[1:])), tuple(map(int, updated.groups()[1:]))
            require(prior[1] == updated[1] and a[0] == b[0] and b >= a and (a[0] != 0 or a[1] == b[1]), "Major, breaking pre-1.0, range, or downgrade changes require review.")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ManualReview("Unexpected API redirect.")


def main():
    output = Path(os.environ["GITHUB_OUTPUT"])
    with output.open("a", encoding="utf-8") as stream:
        stream.write("eligible=false\n")
    try:
        repository = os.environ["GITHUB_REPOSITORY"]
        require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) is not None, "Invalid repository identifier.")
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        number, sha = validate_run(event, repository, os.environ["EXPECTED_WORKFLOW_PATH"])
        opener = urllib.request.build_opener(NoRedirect)

        def api(path):
            request = urllib.request.Request("https://api.github.com/repos/" + repository + path, headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"], "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
            with opener.open(request, timeout=20) as response:
                return json.load(response)

        pr = api(f"/pulls/{number}")
        require(pr["head"]["sha"] == sha, "Head changed after validation.")
        base = pr["base"]["sha"]
        require(re.fullmatch(r"[0-9a-f]{40}", base) is not None, "Invalid base identifier.")
        files = api(f"/pulls/{number}/files?per_page=100")
        commits = api(f"/pulls/{number}/commits?per_page=100")

        def manifest(ref):
            blob = api("/contents/package.json?ref=" + ref)
            require(blob["type"] == "file" and blob["encoding"] == "base64", "Unexpected manifest response.")
            return json.loads(base64.b64decode(blob["content"]))

        validate_update(repository, number, sha, pr, files, commits, manifest(base), manifest(sha), os.environ["DEPENDENCY_LOCKFILE"])
    except ManualReview as error:
        print("Manual review required: " + str(error))
        return
    except (KeyError, TypeError, ValueError):
        print("Manual review required: incomplete or unexpected GitHub metadata.")
        return
    except OSError:
        print("GitHub verification could not complete; no merge was authorized.", file=sys.stderr)
        raise SystemExit(1)
    with output.open("a", encoding="utf-8") as stream:
        stream.write(f"eligible=true\npr_number={number}\nhead_sha={sha}\n")


if __name__ == "__main__":
    main()
