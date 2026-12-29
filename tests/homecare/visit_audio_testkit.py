"""Synthetic files for testing the audio registry. No engine or model is run."""
import hashlib


def synthetic_engine(folder, role="engine"):
    """A fixed stand-in for a bundled executable, with the same permissions as a staged file."""
    data = b"synthetic audio engine"
    path = folder / role
    if not path.exists():
        path.write_bytes(data)
        path.chmod(0o500)
    return {"role": role, "relpath": path.name, "executable": True,
            "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
