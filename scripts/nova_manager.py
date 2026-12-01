#!/usr/bin/env python3
"""Download and verify one official Nova APK; publish a lock for kernel builds."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import urllib.request

RELEASE_API = "https://codeberg.org/api/v1/repos/zako_nya/SukiSU/releases/tags/manager-ci"
DOWNLOAD_PREFIX = "https://codeberg.org/zako_nya/SukiSU/releases/download/manager-ci/"
SOURCE_API = "https://git.zako.shirkneko.top:20004/api/v1/repos/shirkneko/SukiSU"
OFFICIAL_CERT = "947ae944f3de4ed4c21a7e4f7953ecf351bfa2b36239da37a34111ad29993eef"
APK_NAME = re.compile(r"^SukiSU_Nova_[A-Za-z0-9._-]+_([0-9]+)-arm64-v8a-release\.apk$")


def request(url):
    # These endpoints are public. Never forward GitHub credentials to other hosts.
    last_error = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Nova-paired-kernel-build"})
            with urllib.request.urlopen(req, timeout=120) as response:
                return response.read()
        except Exception as error:
            last_error = error
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Request failed: {url}: {last_error}")


def inspect_apk(path, expected_version):
    badging = subprocess.check_output(["aapt", "dump", "badging", str(path)], text=True)
    package = re.search(r"^package: name='([^']+)' versionCode='([0-9]+)' versionName='([^']+)'", badging, re.M)
    if not package or package[1] != "com.sukisu.nova" or int(package[2]) != expected_version:
        raise RuntimeError("APK manifest package/version differs from the selected release; refusing to continue")
    if not re.search(r"^native-code:.*'arm64-v8a'", badging, re.M):
        raise RuntimeError("APK does not contain arm64-v8a native code")
    signatures = subprocess.check_output(
        ["apksigner", "verify", "--verbose", "--print-certs", str(path)], text=True, stderr=subprocess.STDOUT
    )
    certs = re.findall(r"^Signer #[0-9]+ certificate SHA-256 digest: ([0-9a-fA-F]+)$", signatures, re.M)
    if [c.lower() for c in certs] != [OFFICIAL_CERT]:
        raise RuntimeError("APK signature is not the trusted official Nova certificate")
    version_name = package[3]
    if not re.fullmatch(r"v?[0-9][A-Za-z0-9._-]*", version_name):
        raise RuntimeError("Unexpected APK versionName")
    return version_name


def resolve():
    release = json.loads(request(RELEASE_API))
    if release.get("draft") or release.get("tag_name") != "manager-ci":
        raise RuntimeError("Expected the public official manager-ci release")
    candidates = []
    for asset in release.get("assets", []):
        match = APK_NAME.fullmatch(asset.get("name", ""))
        if match and asset.get("browser_download_url") == DOWNLOAD_PREFIX + asset["name"]:
            candidates.append((int(match[1]), asset))
    if not candidates:
        raise RuntimeError("No official arm64 Manager asset; old GitHub APK fallback is deliberately disabled")
    version, asset = max(candidates, key=lambda item: item[0])
    commit = re.search(r"Commit:\s*`([0-9a-f]{40})`", release.get("body", ""))
    if not commit:
        raise RuntimeError("Manager release does not identify its source commit")
    main_sha = commit[1]
    main = json.loads(request(f"{SOURCE_API}/git/commits/{main_sha}"))
    if main.get("sha") != main_sha:
        raise RuntimeError("Manager source commit could not be verified")
    builtin = json.loads(request(f"{SOURCE_API}/branches/builtin"))
    builtin_sha = builtin["commit"]["id"]
    if not re.fullmatch(r"[0-9a-f]{40}", builtin_sha):
        raise RuntimeError("Invalid builtin commit")

    directory = Path("manager-artifacts/SukiSU-Nova")
    directory.mkdir(parents=True, exist_ok=True)
    if list(directory.glob("*.apk")):
        raise RuntimeError("Output directory already contains APKs; use a fresh build workspace")
    with tempfile.TemporaryDirectory(prefix="nova-apk-") as temp:
        apk = Path(temp) / asset["name"]
        payload = request(asset["browser_download_url"])
        if len(payload) != asset["size"]:
            raise RuntimeError("Downloaded APK size differs from release metadata")
        apk.write_bytes(payload)
        version_name = inspect_apk(apk, version)
        digest = hashlib.sha256(payload).hexdigest()
        (directory / asset["name"]).write_bytes(payload)
    lock = {
        "version": version,
        "version_name": version_name,
        "package": "com.sukisu.nova",
        "apk_name": asset["name"],
        "apk_sha256": digest,
        "certificate_sha256": OFFICIAL_CERT,
        "source_url": asset["browser_download_url"],
        "manager_commit": main_sha,
        "builtin_commit": builtin_sha,
    }
    encoded = json.dumps(lock, separators=(",", ":"), ensure_ascii=True)
    Path("nova-lock.json").write_text(encoded + "\n")
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write(f"lock={encoded}\n")
    with open(os.environ["GITHUB_ENV"], "a") as output:
        output.write(f"NOVA_VERIFIED_VERSION={version}\n")
    print(f"Verified official Manager: {version_name} ({version}), SHA256={digest}")
    print(f"Pinned Manager commit: {main_sha}; builtin commit: {builtin_sha}")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write(f"### Verified Nova Manager\n\n- Version: {version_name} / **{version}**\n")
        summary.write(f"- APK SHA256: `{digest}`\n- Manager source: `{main_sha}`\n- Kernel source: `{builtin_sha}`\n")
        summary.write("- APK signature verified against the official Nova certificate.\n")


if __name__ == "__main__":
    resolve()
