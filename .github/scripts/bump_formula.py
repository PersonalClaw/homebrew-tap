"""Point the formula at PersonalClaw's newest release: its url and sha256 lines, nothing else.

Run by .github/workflows/bump.yml, and by hand the same way:

    python3 -I .github/scripts/bump_formula.py

It acts only on a release that both PyPI and GitHub say is the newest, and it checks both
before it touches the file:

- PyPI's newest version is a plain release (digits and dots, no pre or dev part) and is no
  older than the formula's. VERSION, when set, has to be that same version: a run that pins a
  version (the workflow's second job does) refuses if PyPI has moved on since.
- PersonalClaw/PersonalClaw has a published release vX.Y.Z for it, not a draft and not a
  prerelease, carrying personalclaw-X.Y.Z.tar.gz.
- The sdist url is the opaque files.pythonhosted.org path for that version, the form brew
  style's FormulaAudit/PyPiUrls cop asks for.
- One sha256 throughout: PyPI's digest, the downloaded file's, and the GitHub release asset's
  digest have to be the same 64 hex characters.

After the rewrite, the file may differ from what was read in those two lines only. The workflow
then checks the downloaded file's build provenance with `gh attestation verify` (DOWNLOAD names
where the file is kept for that).

A formula already at the newest release gets the same checks, so every run checks the chain,
bump or not.

Writes `changed`, `version` and `previous` to $GITHUB_OUTPUT when it is set. Exits 0 when the
formula is already current and checks out, and 1, saying why, on anything it refuses.
"""

import hashlib
import json
import os
import re
import sys
import urllib.request

FORMULA = os.environ.get("FORMULA", "Formula/personalclaw.rb")
PYPI = "https://pypi.org/pypi/personalclaw/json"
RELEASES = "https://api.github.com/repos/PersonalClaw/PersonalClaw/releases/tags/"
RELEASE = re.compile(r"^[0-9]+(\.[0-9]+){2}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
URL_LINE = re.compile(r'^  url "([^"]+)"$')
SHA_LINE = re.compile(r'^  sha256 "([^"]*)"$')
TIMEOUT = 60


def refuse(why):
    print(f"bump refused: {why}", file=sys.stderr)
    sys.exit(1)


def sdist_url(version):
    return re.compile(
        r"^https://files\.pythonhosted\.org/packages/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{60}/"
        + re.escape(f"personalclaw-{version}.tar.gz")
        + "$"
    )


def as_tuple(version):
    return tuple(int(part) for part in version.split("."))


def fetch_json(url, headers=None):
    request = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
        return json.load(answer)


def newest_on_pypi(wanted):
    meta = fetch_json(PYPI)
    version = meta.get("info", {}).get("version", "")
    if not RELEASE.match(version):
        refuse(f"PyPI's newest version {version!r} is not a plain release")
    if wanted and version != wanted:
        refuse(f"PyPI's newest is {version}, not {wanted}")
    sdists = [u for u in meta.get("urls", []) if u.get("packagetype") == "sdist"]
    if len(sdists) != 1:
        refuse(f"{version} has {len(sdists)} sdists on PyPI, not one")
    sdist = sdists[0]
    if sdist.get("yanked"):
        refuse(f"{version}'s sdist is yanked")
    url = sdist.get("url", "")
    sha = sdist.get("digests", {}).get("sha256", "")
    if not sdist_url(version).match(url):
        refuse(f"{url!r} is not {version}'s sdist on files.pythonhosted.org")
    if not SHA256.match(sha):
        refuse(f"PyPI's digest {sha!r} is not a sha256")
    return version, url, sha


def release_digest(version):
    """The GitHub release asset's sha256 for this version's sdist, after the release's checks."""
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GH_TOKEN", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    tag = f"v{version}"
    release = fetch_json(RELEASES + tag, headers)
    if release.get("tag_name") != tag:
        refuse(f"the release answered for {tag} is {release.get('tag_name')!r}")
    if release.get("draft") or not release.get("published_at"):
        refuse(f"{tag} is not a published release")
    if release.get("prerelease"):
        refuse(f"{tag} is a prerelease")
    name = f"personalclaw-{version}.tar.gz"
    assets = [a for a in release.get("assets", []) if a.get("name") == name]
    if len(assets) != 1:
        refuse(f"{tag} carries {len(assets)} assets named {name}, not one")
    digest = assets[0].get("digest") or ""
    if not digest.startswith("sha256:") or not SHA256.match(digest[len("sha256:"):]):
        refuse(f"{tag}'s {name} has no sha256 digest ({digest!r})")
    return digest[len("sha256:"):]


def download(url, keep):
    digest = hashlib.sha256()
    out = open(keep, "wb") if keep else None
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as answer:
            for chunk in iter(lambda: answer.read(1 << 20), b""):
                digest.update(chunk)
                if out:
                    out.write(chunk)
    finally:
        if out:
            out.close()
    return digest.hexdigest()


def the_one(lines, pattern, what):
    found = [i for i, line in enumerate(lines) if pattern.match(line)]
    if len(found) != 1:
        refuse(f"{FORMULA} has {len(found)} top-level {what} lines, not one")
    return found[0]


def write_outputs(**values):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as out:
            for key, value in values.items():
                out.write(f"{key}={value}\n")


def main():
    wanted = os.environ.get("VERSION", "").strip()
    if wanted and not RELEASE.match(wanted):
        refuse(f"VERSION {wanted!r} is not a plain release")
    with open(FORMULA, encoding="utf-8") as f:
        text = f.read()
    lines = text.split("\n")
    u, s = the_one(lines, URL_LINE, "url"), the_one(lines, SHA_LINE, "sha256")
    current_url = URL_LINE.match(lines[u]).group(1)
    current = re.search(r"/personalclaw-([0-9.]+)\.tar\.gz$", current_url)
    if not current or not RELEASE.match(current.group(1)):
        refuse(f"the formula's url {current_url!r} names no release")
    previous = current.group(1)

    version, url, sha = newest_on_pypi(wanted)
    if as_tuple(version) < as_tuple(previous):
        refuse(f"PyPI's newest, {version}, is older than the formula's {previous}")
    current_sha = SHA_LINE.match(lines[s]).group(1)
    if url == current_url and current_sha != sha:
        refuse(f"{version}'s url is the formula's but its sha256 is not")
    # Checked whether or not a bump is due: a formula already at the newest release is held to
    # the same release, digest and download checks (and the workflow's attestation check) as a
    # bump, so a run with nothing to do still shows the chain holds.
    on_github = release_digest(version)
    if on_github != sha:
        refuse(f"the v{version} release's sdist digest is {on_github}, PyPI's is {sha}")
    got = download(url, os.environ.get("DOWNLOAD", ""))
    if got != sha:
        refuse(f"the downloaded sdist hashes to {got}, PyPI and the release say {sha}")
    if url == current_url:
        print(f"the formula is already at {version}: PyPI, v{version}'s release and the file agree")
        write_outputs(changed="false", version=version, previous=previous)
        return

    lines[u] = f'  url "{url}"'
    lines[s] = f'  sha256 "{sha}"'
    new = "\n".join(lines)
    moved = [i for i, (a, b) in enumerate(zip(text.split("\n"), new.split("\n"))) if a != b]
    if len(new.split("\n")) != len(text.split("\n")) or not set(moved) <= {u, s}:
        refuse(f"the rewrite moved lines {moved}, not only url and sha256")
    with open(FORMULA, "w", encoding="utf-8") as f:
        f.write(new)
    print(f"the formula moves from {previous} to {version}: {url} {sha}")
    write_outputs(changed="true", version=version, previous=previous)


if __name__ == "__main__":
    main()
