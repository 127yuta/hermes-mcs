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
    """Never derive the publication list from a directory scan, a tag or a document URL."""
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


def sources(commit, images):
    """Before the book existed, keep the user guide (original README on early releases) and its companions."""
    docs = {}
    tree = git("ls-tree", "-r", commit, "--", "README.md", "docs").decode()
    for line in tree.splitlines():
        entry, path = line.split("\t", 1)
        if entry.startswith("100644 blob "):
            docs[path] = entry.split()[-1]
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
        date = datetime.fromisoformat(item["published"])
        if date.tzinfo != UTC or type(item["id"]) is not int or item["id"] < 1:
            raise ValueError(f"Invalid publication for {tag}")
        result.append({"tag": tag, "id": item["id"], "published": item["published"],
                       "commit": commit, "documents": sources(commit, images.get(tag, {}))})
    return result


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def passages(editions):
    """Keep shared lines once. A document must reconstruct the exact original UTF-8 Git blob."""
    lines, documents = {}, {}
    for item in editions:
        for oid in item["documents"].values():
            if oid in documents:
                continue
            blob = git("cat-file", "blob", oid)
            if (not 0 < len(blob) <= 1024 * 1024
                    or sha1(f"blob {len(blob)}\0".encode() + blob, usedforsecurity=False).hexdigest() != oid):
                raise ValueError("Unexpected document")
            documents[oid] = [lines.setdefault(line, len(lines)) for line in blob.decode().split("\n")]
    return ('{"documents":{\n' + ",\n".join(encode(k) + ":" + encode(v) for k, v in documents.items())
            + '\n},"lines":[\n' + ",\n".join(map(encode, lines)) + "\n]}\n").encode()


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
    check_images(artwork, args.write)
    index = ("[\n" + ",\n".join(map(encode, entries)) + "\n]\n").encode()
    text = passages(entries)
    if args.write:
        if INDEX.exists():
            old = json.loads(INDEX.read_bytes())
            if entries[:len(old)] != old:
                raise ValueError("An archived edition changed")
        INDEX.write_bytes(index)
        TEXT.write_bytes(text)
    if INDEX.read_bytes() != index or TEXT.read_bytes() != text:
        raise ValueError("Archived guides are out of date")
    print(f"{len(entries)} editions, {len(json.loads(text)['documents'])} distinct documents")


if __name__ == "__main__":
    main()
