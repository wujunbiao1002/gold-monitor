"""Run over SSH from stdin. Only the service directory's IMAGE_TAG is managed."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

SERVICE = "gold-monitor"


def with_tag(data, tag):
    # Edit bytes in place within the text so comments, line endings and secrets survive.
    key = rb"(?m)^(?:\xef\xbb\xbf)?[ \t]*(?:export[ \t]+)?IMAGE_TAG[ \t]*[=:]"
    matches = list(re.finditer(key, data))
    if not matches:
        newline = b"\r\n" if b"\r\n" in data else b"\n"
        if data and not data.endswith(b"\n"):
            data += newline
        return data + b"IMAGE_TAG=" + tag + newline
    if len(matches) != 1:
        sys.exit("Keep a single IMAGE_TAG assignment in the service .env.")
    start = matches[0].end()
    value = re.match(
        rb"""[ \t]*("[^"\r\n]*"|'[^'\r\n]*'|[a-zA-Z0-9_.-]*)(?=[ \t]*(?:#[^\r\n]*)?(?:\r?\n|\Z))""",
        data[start:],
    )
    if not value:
        sys.exit("Use a single-line Docker tag for IMAGE_TAG in the service .env.")
    suffix = data[start + value.end(1):]
    if suffix.startswith(b"#"):
        suffix = b" " + suffix
    return data[:start + value.start(1)] + tag + suffix


def deploy(base, config, image):
    if not re.fullmatch(r"ghcr\.io/[a-z0-9._-]+/" + SERVICE + r":[0-9a-f]{40}", image):
        sys.exit("Expected a GHCR image tagged with the full Git commit SHA.")
    base = Path(base)
    manifest = base / "compose.yml"
    env = base / ".env"
    if not manifest.is_file() or not env.is_file() or env.is_symlink():
        sys.exit("Prepare compose.yml and a regular .env file in the service directory first.")

    manifest_bytes = manifest.read_bytes()
    original = env.read_bytes()
    metadata = env.stat()
    tag = image.rsplit(":", 1)[1]
    updated = with_tag(original, tag.encode("ascii"))
    # Keep the new version private and on the same filesystem until startup succeeds.
    with tempfile.TemporaryDirectory(dir=str(base), prefix=".deploy-") as directory:
        candidate = Path(directory) / ".env"
        candidate.write_bytes(updated)
        compose = [
            "docker", "--config", config, "compose", "-p", SERVICE, "-f", "compose.yml",
            "--env-file", str(candidate),
        ]
        # An inherited shell variable would otherwise override the device's settings.
        variables = os.environ.copy()
        variables.pop("IMAGE_TAG", None)

        def run(*args, **kwargs):
            return subprocess.run(compose + list(args), cwd=str(base), env=variables, check=True, **kwargs)

        print("Checking the device Compose configuration", flush=True)
        try:
            result = run("config", "--format", "json", stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except subprocess.CalledProcessError:
            sys.exit("Invalid device configuration. Check docker compose config locally with IMAGE_TAG set.")
        service = json.loads(result.stdout)["services"].get(SERVICE, {})
        if service.get("image") != image:
            sys.exit("Set services." + SERVICE + ".image in compose.yml to " +
                     image.rsplit(":", 1)[0] + ":${IMAGE_TAG} before deploying.")

        def check_config():
            if (env.is_symlink() or env.stat().st_ctime_ns != metadata.st_ctime_ns
                    or env.read_bytes() != original or manifest.read_bytes() != manifest_bytes):
                sys.exit("Device configuration changed during deployment. Check the running service and retry.")

        print("Pulling " + image, flush=True)
        run("pull", SERVICE)
        check_config()
        print("Updating " + SERVICE, flush=True)
        run("up", "-d", "--no-deps", "--wait", "--wait-timeout", "120", SERVICE)
        check_config()
        if updated != original:
            current = candidate.stat()
            if (current.st_uid, current.st_gid) != (metadata.st_uid, metadata.st_gid):
                os.chown(candidate, metadata.st_uid, metadata.st_gid)
            candidate.chmod(stat.S_IMODE(metadata.st_mode))
            os.replace(candidate, env)
        print("Deployed " + image, flush=True)


if __name__ == "__main__":
    try:
        deploy(*sys.argv[1:])
    except subprocess.CalledProcessError as error:
        sys.exit("Compose failed (exit {}). Check the running service before retrying.".format(error.returncode))
