"""Send only the changes between two Info-ZIP player builds. Never publish."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

REPO = "Tsibec/Tsibec-sts2-gojo"
ZIP = "GojoSkin.zip"
PCK = "GojoSkin/GojoSkin.pck"
PATCH = "delta.zip"


def check(ok, message):
    if not ok:
        raise SystemExit(message)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def gh(*args, **kwargs):
    return subprocess.check_output(["gh", *args, "-R", REPO], **kwargs)


def tag(path):
    with zipfile.ZipFile(path) as z:
        version = json.loads(z.read("GojoSkin/GojoSkin.json"))["version"]
        check(re.fullmatch(r"\d+\.\d+\.\d+", version), "Invalid version")
        return "v" + version


def release(name):
    check(re.fullmatch(r"v\d+\.\d+\.\d+", name), "Invalid tag")
    return json.loads(gh("release", "view", name, "--json", "isDraft,assets,tagName"))


def draft(name, assets):
    info = release(name)
    check(info["isDraft"] and info["tagName"] == name, "Expected an unpublished draft")
    found = {a["name"]: a["digest"] for a in info["assets"]}
    check(found == {n: "sha256:" + h for n, h in assets.items()}, "Unexpected draft assets")


def unpack(path, dest):
    with zipfile.ZipFile(path) as z:
        Path(dest).write_bytes(z.read(PCK))


def payload(path, name):
    # Info-ZIP -X writes no extra local fields. Keep the original ZIP headers,
    # timestamps and directory, replacing only the large compressed stream.
    with zipfile.ZipFile(path) as z:
        info = z.getinfo(name)
        check(info.compress_type == zipfile.ZIP_DEFLATED and not info.extra, "Use zip -X")
        start = info.header_offset + 30 + len(name.encode())
        return start, start + info.compress_size


def make(base, target):
    unpack(base, "old")
    unpack(target, "new")
    subprocess.run(["zstd", "-1", "--patch-from=old", "new", "-o", "diff"], check=True)
    start, end = payload(target, PCK)
    data = target.read_bytes()
    with zipfile.ZipFile(PATCH, "x") as z:
        z.writestr("head", data[:start])
        z.writestr("tail", data[end:])
        z.write("diff")
        z.writestr("base", sha(base))
    print("Delta bytes:", Path(PATCH).stat().st_size, flush=True)


def restore(base, digest):
    with zipfile.ZipFile(PATCH) as z:
        check(z.read("base").decode() == sha(base), "Wrong base ZIP")
        unpack(base, "source")
        Path("changes").write_bytes(z.read("diff"))
        subprocess.run(["zstd", "-d", "--long=28", "--patch-from=source",
                        "changes", "-o", "resource"], check=True)
        subprocess.run(["zip", "-qX", "packed.zip", "resource"], check=True)
        start, end = payload("packed.zip", "resource")
        with open(ZIP, "xb") as out:
            out.write(z.read("head"))
            out.write(Path("packed.zip").read_bytes()[start:end])
            out.write(z.read("tail"))
    check(sha(ZIP) == digest, "Reconstructed ZIP hash mismatch")
    print("Verified SHA-256:", digest, flush=True)


def send(base, target, local):
    old, new = tag(base), tag(target)
    digest = sha(target)
    make(base, target)
    restore(base, digest)
    if local:
        return
    check(old != new, "Version unchanged")
    check(Path(PATCH).stat().st_size < 30_000_000, "Delta > 30 MB, inspect before upload")
    check(any(a["name"] == ZIP and a["digest"] == "sha256:" + sha(base)
              for a in release(old)["assets"]), "Base differs from GitHub")
    draft(new, {})
    patch = sha(PATCH)
    gh("release", "upload", new, PATCH)
    draft(new, {PATCH: patch})
    print(gh("workflow", "run", "delta.yml", "--ref", "main", "-f", "base="+old,
             "-f", "target="+new, "-f", "digest="+digest, "-f", "patch="+patch).decode())


def cloud():
    old, new, digest, patch = (os.environ[k] for k in ("BASE", "TARGET", "DIGEST", "PATCH"))
    draft(new, {PATCH: patch})
    release(old)
    gh("release", "download", old, "-p", ZIP, "-O", "old.zip")
    gh("release", "download", new, "-p", PATCH)
    check(sha(PATCH) == patch, "Wrong delta")
    restore("old.zip", digest)
    check(tag(ZIP) == new, "Wrong target version")
    draft(new, {PATCH: patch})
    gh("release", "upload", new, ZIP)
    draft(new, {PATCH: patch, ZIP: digest})
    gh("release", "delete-asset", new, PATCH, "--yes")
    draft(new, {ZIP: digest})


if __name__ == "__main__":
    args = sys.argv[1:]
    with tempfile.TemporaryDirectory() as tmp:
        if args == ["--restore"]:
            os.chdir(tmp)
            cloud()
        else:
            check(len(args) == 2 or (len(args) == 3 and args[2] == "--local"),
                  "Usage: delta.py BASE.zip NEW.zip [--local] (create empty draft first)")
            paths = [Path(p).resolve() for p in args[:2]]
            os.chdir(tmp)
            send(*paths, local=len(args) == 3)
