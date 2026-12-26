"""Freeze the public user guides from reviewed Git objects. The site build itself never needs Git."""
import argparse
from datetime import UTC, datetime
from hashlib import sha1, sha256
import json
from pathlib import Path
import re
import subprocess

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
INDEX = HERE / "editions.json"
TEXT = HERE / "passages.json"
ART = HERE / "artwork"
PLATES = HERE / "artwork.json"
OID = re.compile(r"[0-9a-f]{40}")
BOOK = "docs/guides/manual/"
MAX_VOLUME = 1 << 20  # Per-file budget in mcs/ops/release_owner_source.py.


def git(*args):
    return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=ROOT)


def public_image(image):
    """Strip PNG metadata. Keep all pixels, the original color space and the original compression."""
    if not image.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Invalid PNG")
    parts = [image[:8]]
    pos = 8
    while pos < len(image):
        size = int.from_bytes(image[pos:pos + 4], "big")
        kind = image[pos + 4:pos + 8]
        end = pos + size + 12
        if end > len(image):
            raise ValueError("Truncated image")
        if kind not in {b"eXIf", b"tEXt", b"tIME"}:
            if kind not in {b"IHDR", b"IDAT", b"IEND", b"sRGB", b"cHRM", b"bKGD"}:
                raise ValueError("Unreviewed PNG chunk")
            parts.append(image[pos:end])
        pos = end
    return b"".join(parts)


def image_sources(catalog):
    """Map every approved illustration to the exact editions and source objects in which it appeared."""
    sources = {}
    for record in catalog:
        if not re.fullmatch(r"[0-9a-f]{40}", record["oid"]) or not record["tags"]:
            raise ValueError("Unverified artwork")
        for tag in record["tags"]:
            images = sources.setdefault(tag, {})
            if record["path"] in images:
                raise ValueError("Duplicate illustration")
            images[record["path"]] = record["oid"]
    return sources


def check_images(catalog, write):
    """Only publish bytes matching the reviewed catalog, never files discovered by directory scan."""
    if write:
        ART.mkdir(exist_ok=True)
    for item in catalog:
        name = item["file"]
        if not re.fullmatch(r"[a-f0-9]{64}\.(?:png|svg)", name) or not item["path"].endswith(name[64:]):
            raise ValueError("Invalid artwork name")
        image = git("cat-file", "blob", item["oid"])
        if name.endswith(".png"):
            image = public_image(image)
        if sha256(image).hexdigest() != name[:64]:
            raise ValueError("The reviewed artwork differs from the expected public bytes")
        path = ART / name
        if write and not path.exists():
            with path.open("xb") as out:
                out.write(image)
        if path.is_symlink() or not path.is_file() or path.read_bytes() != image:
            raise ValueError("Missing or changed manual illustration")


def tracked(commit, *paths):
    """Only ordinary files can be read, never symlinks, submodules or executable blobs."""
    tree = git("ls-tree", "-r", commit, "--", *paths).decode()
    found = {}
    for line in tree.splitlines():
        entry, path = line.split("\t", 1)
        if entry.startswith("100644 blob "):
            found[path] = entry.split()[-1]
    return found


def book_images(commit):
    """Each edition from v1.5.2 owns its published PNG list, even when a later book reuses filenames."""
    index = "scripts/development/manual_site/screens.json"
    files = tracked(commit, index, "docs/screenshots/careboard")
    pins = json.loads(git("cat-file", "blob", files[index]))
    if not isinstance(pins, dict) or not pins:
        raise ValueError("Missing screen inventory")
    for name, (_, _, version, digest) in pins.items():
        if not re.fullmatch("[a-z][a-z0-9-]*", name):
            raise ValueError("Invalid screen name")
        path = f"docs/screenshots/careboard/{name}.png"
        oid = files[path]
        image = git("cat-file", "blob", oid)
        if sha256(image).hexdigest() != digest or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}", version):
            raise ValueError("Unverified screen capture")
        data = public_image(image)
        yield {"oid": oid, "path": path, "file": sha256(data).hexdigest() + ".png",
               "width": int.from_bytes(data[16:20], "big"), "height": int.from_bytes(data[20:24], "big"),
               "version": version}


def include_screens(entries, artwork):
    """Only append photos from the pinned inventory. Keep earlier edition assignments intact."""
    pins = {(r["path"], tag): r for r in artwork for tag in r["tags"]}
    for item in entries:
        if not any(path.startswith(BOOK) for path in item["documents"]):
            continue
        tag = item["tag"]
        for photo in book_images(item["commit"]):
            if old := pins.get((photo["path"], tag)):
                if old != dict(photo, tags=old["tags"]):
                    raise ValueError("Changed historical image")
                continue
            same = next((r for r in artwork if r == dict(photo, tags=r["tags"])), None)
            if same:
                same["tags"].append(tag)
            else:
                artwork.append(dict(photo, tags=[tag]))


def sources(commit, images):
    """Before the book existed, keep the user guide (original README on early releases) and its companions."""
    docs = tracked(commit, "README.md", "docs")
    if any(docs.get(path) != oid for path, oid in images.items()):
        raise ValueError(f"Illustration does not belong to this edition: {commit}")
    chapters = sorted(p for p in docs if re.fullmatch(BOOK + r"[a-z][a-z-]*\.md", p))
    if chapters:
        return {p: docs[p] for p in chapters}
    paths = []
    for name in ("USER_GUIDE", "LOCAL_CHAT", "EASY_SETUP"):
        files = [p for p in (f"docs/guides/{name}.md", f"docs/{name}.md") if p in docs]
        if len(files) > 1:
            raise ValueError(f"Ambiguous guide for {commit}")
        if name == "USER_GUIDE" and not files:
            paths.append("README.md")
        paths.extend(files)
    return {p: docs[p] for p in paths}


def catalog(releases, refs, images):
    """Only accept a full list of older formal releases, with local and public tags pointing to the same code."""
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    versions = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.M)
    expected = ["v" + v for v in reversed(versions[1:])]
    by_tag = {item["tag"]: item for item in releases}
    if (not expected or len(by_tag) != len(releases) or set(expected) != by_tag.keys()
            or len(set(expected)) != len(expected) or len({item["id"] for item in releases}) != len(expected)):
        raise ValueError("Previous CHANGELOG editions must match every distinct published release")
    if not images.keys() <= by_tag.keys():
        raise ValueError("Artwork for unpublished edition")
    result = []
    for tag in expected:
        item = by_tag[tag]
        ref = "refs/tags/" + tag
        raw = refs[ref]
        commit = refs.get(ref + "^{}", raw)
        if (not OID.fullmatch(raw) or not OID.fullmatch(commit)
                or git("rev-parse", ref, ref + "^{commit}").decode().splitlines() != [raw, commit]):
            raise ValueError(f"Tag does not match the public commit for {tag}")
        if set(item) != {"tag", "id", "published"} or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", item["published"]):
            raise ValueError("Expected the filtered list of formal releases")
        date = datetime.fromisoformat(item["published"])
        if date.tzinfo != UTC or type(item["id"]) is not int or item["id"] < 1:
            raise ValueError(f"Invalid publication for {tag}")
        result.append({"tag": tag, "id": item["id"], "published": item["published"],
                       "commit": commit, "documents": sources(commit, images.get(tag, {}))})
    return result


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _document(oid):
    blob = git("cat-file", "blob", oid)
    if (not 0 < len(blob) <= MAX_VOLUME
            or sha1(f"blob {len(blob)}\0".encode() + blob, usedforsecurity=False).hexdigest() != oid):
        raise ValueError("Unexpected document")
    return blob.decode().split("\n")


def _volume(contents):
    """Deduplicate lines within one self-contained volume, preserving exact UTF-8 Git blobs."""
    lines = {}
    documents = {oid: [lines.setdefault(line, len(lines)) for line in rows] for oid, rows in contents.items()}
    return ('{"documents":{\n' + ",\n".join(encode(k) + ":" + encode(v) for k, v in documents.items())
            + '\n},"lines":[\n' + ",\n".join(map(encode, lines)) + "\n]}\n").encode()


def passage_files(editions):
    """Start a new file at an edition boundary. Appending a release never moves an older one."""
    files, current = {}, {}
    path = TEXT
    for edition in editions:
        chapters = {}
        for oid in edition["documents"].values():
            chapters[oid] = current.get(oid) or _document(oid)
        contents = current | chapters
        encoded = _volume(contents)
        if len(encoded) > MAX_VOLUME:
            encoded = _volume(chapters)
            if len(encoded) > MAX_VOLUME:
                raise ValueError(f"Archived edition exceeds the volume limit: {edition['tag']}")
            edition["startsVolume"] = True
            path = TEXT.with_name(f"passages-{edition['tag']}.json")
            contents = chapters
        files[path] = encoded
        current = contents
    return files


def records(values):
    return ("[\n" + ",\n".join(map(encode, values)) + "\n]\n").encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--releases", type=Path, required=True)
    parser.add_argument("--refs", type=Path, required=True)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    refs = {}
    for line in args.refs.read_text(encoding="utf-8").splitlines():
        oid, name = line.split("\t")
        if name in refs:
            raise ValueError("Duplicate tag")
        refs[name] = oid
    artwork = json.loads(PLATES.read_bytes())
    entries = catalog(json.loads(args.releases.read_bytes()), refs, image_sources(artwork))
    texts = passage_files(entries)
    if INDEX.exists():
        old = json.loads(INDEX.read_bytes())
        if entries[:len(old)] != old:
            raise ValueError("An archived edition changed")
    include_screens(entries, artwork)
    outputs = {INDEX: records(entries), **texts, PLATES: records(artwork)}
    check_images(artwork, args.write)
    for path, data in outputs.items():
        if args.write and (not path.exists() or path.read_bytes() != data):
            path.write_bytes(data)
        if path.read_bytes() != data:
            raise ValueError("Archived guides are out of date")
    documents = {oid for item in entries for oid in item["documents"].values()}
    print(f"{len(entries)} editions, {len(documents)} distinct documents, {len(texts)} volumes")


if __name__ == "__main__":
    main()
