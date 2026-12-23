"""Explicit owner tool, excluded from both runtime images."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import tempfile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from radio.contract import require, unique_object
from .weights import SOURCES, check_pin


class HubOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urlsplit(newurl)
        require(u.scheme == "https" and u.port in (None, 443) and u.username is None
                and (u.hostname == "huggingface.co" or
                     (u.hostname or "").endswith((".huggingface.co", ".hf.co"))))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class LicenseError(ValueError):
    """The publisher must explicitly identify the expected license."""


def _metadata(opener, url, repo, license_id):
    with opener.open(url, timeout=30) as response:
        raw = response.read((2 << 20) + 1)
    require(len(raw) <= 2 << 20)
    metadata = json.loads(raw, object_pairs_hook=unique_object)
    require(isinstance(metadata, dict) and metadata.get("id") == repo)
    card = metadata.get("cardData")
    if not isinstance(card, dict) or card.get("license") != license_id:
        raise LicenseError("Publisher license is missing or unexpected. Cannot verify this revision.")
    require(isinstance(metadata.get("sha"), str) and re.fullmatch("[a-f0-9]{40}", metadata["sha"]))
    return metadata


def resolve(opener, name):
    repo, filename, license_id = SOURCES[name]
    url = f"https://huggingface.co/api/models/{repo}"
    revision = _metadata(opener, url, repo, license_id)["sha"]
    metadata = _metadata(opener, f"{url}/revision/{revision}?blobs=true", repo, license_id)
    require(metadata["sha"] == revision)
    entry, = [f for f in metadata["siblings"] if f["rfilename"] == filename]
    pin = dict(repo=repo, filename=filename, license=license_id, revision=metadata["sha"],
               size=entry["size"], sha256=entry["lfs"]["sha256"])
    check_pin(name, pin)
    require(type(entry["lfs"]["size"]) is int and entry["size"] == entry["lfs"]["size"])
    return pin


def fetch(opener, pin, root):
    url = 'https://huggingface.co/{repo}/resolve/{revision}/{filename}'.format(**pin)
    with opener.open(url, timeout=90) as response, (root / pin["filename"]).open("xb") as output:
        digest = hashlib.sha256()
        size = 0
        while block := response.read(1 << 20):
            size += len(block)
            require(size <= pin["size"])
            digest.update(block)
            output.write(block)
        require(size == pin["size"] and digest.hexdigest() == pin["sha256"])
        output.flush()
        os.fsync(output.fileno())


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("directory", type=Path, help="New absolute directory outside Relay")
    args.add_argument("models", choices=sorted(SOURCES), nargs="+")
    options = args.parse_args()
    dest = options.directory
    require(dest.is_absolute() and dest.resolve() == dest and not os.path.lexists(dest)
            and not dest.is_relative_to(Path(__file__).resolve().parents[1]))
    os.umask(0o077)
    hub = build_opener(HubOnly)
    pins = {name: resolve(hub, name) for name in options.models}
    print(json.dumps(pins, indent=2))
    for p in pins.values():
        print("https://huggingface.co/{repo}/tree/{revision}".format(**p))
    print("Check every revision, license, size and SHA-256 against the publisher before accepting.")
    if input("Type VERIFY to accept these exact pins and download them: ") != "VERIFY":
        raise SystemExit("Cancelled before downloading weights")
    # Install all or none, using a new private sibling on the same filesystem.
    with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
        root = Path(scratch)
        for pin in pins.values():
            fetch(hub, pin, root)
        (root / "verified.json").write_text(json.dumps(pins, indent=2))
        require(not os.path.lexists(dest))
        root.rename(dest)
    print("Installed verified local weights. Preserve verified.json in a private backup.")


if __name__ == "__main__":
    try:
        main()
    except LicenseError as error:
        raise SystemExit(str(error)) from None
    except Exception:
        raise SystemExit("Preparation failed. Check the model source, permissions, free space and digests.") from None
