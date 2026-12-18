"""The resident CSRF key file recovers from a crash between its link and unlink. Synthetic files only."""
import os

import mcs_local_chat as chat


def _folder(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir(mode=0o700)
    return folder, folder / "local-chat.sock", folder / "local-chat.sock.csrf"


def _key(path):
    path.write_bytes(os.urandom(chat.CSRF_KEY_BYTES))
    path.chmod(0o600)


def test_a_leftover_temporary_link_is_removed_and_the_shared_key_used_again(tmp_path):
    folder, sock, key = _folder(tmp_path)
    _key(key)
    kept = key.read_bytes()
    # a launch crashed after os.link and before unlink: the key file has two links
    leftover = folder / "local-chat.sock.csrf.0123456789abcdef.tmp"
    os.link(key, leftover)
    first = chat.resident_csrf_key(sock, "workspace")
    assert first == chat.resident_csrf_key(sock, "workspace")
    assert not leftover.exists() and key.read_bytes() == kept and key.stat().st_nlink == 1
    assert not [p.name for p in folder.iterdir() if p.name.endswith(".tmp")]


def test_a_launch_between_another_launchs_link_and_unlink_gets_the_same_key(tmp_path, monkeypatch):
    folder, sock, key = _folder(tmp_path)
    real_link, keys = os.link, []

    def link_then_race(src, dst):
        real_link(src, dst)
        # another launch reads while this one still holds its temporary name
        keys.append(chat.resident_csrf_key(sock, "workspace"))
    monkeypatch.setattr(chat.os, "link", link_then_race)
    keys.append(chat.resident_csrf_key(sock, "workspace"))
    assert keys[0] == keys[1]
    monkeypatch.setattr(chat.os, "link", real_link)
    assert chat.resident_csrf_key(sock, "workspace") == keys[0]
    assert key.stat().st_nlink == 1
    assert not [p.name for p in folder.iterdir() if p.name.endswith(".tmp")]


def test_only_the_own_temporary_name_of_the_same_file_is_removed(tmp_path):
    folder, sock, key = _folder(tmp_path)
    _key(key)
    # The key has exactly one extra link, but under another name: nothing of ours, so nothing is removed,
    # not a name of our pattern that is another file nor a symlink of our pattern pointing at the key.
    other = folder / "copy-of-key"
    os.link(key, other)
    stranger = folder / "local-chat.sock.csrf.fedcba9876543210.tmp"
    _key(stranger)
    pointer = folder / "local-chat.sock.csrf.aaaaaaaaaaaaaaaa.tmp"
    pointer.symlink_to(key)
    assert key.stat().st_nlink == 2
    assert chat.resident_csrf_key(sock, "workspace") != chat.resident_csrf_key(sock, "workspace")
    assert other.exists() and stranger.exists() and pointer.is_symlink() and key.stat().st_nlink == 2
    # three links (ours plus a foreign one): nothing is removed either
    third = folder / "local-chat.sock.csrf.bbbbbbbbbbbbbbbb.tmp"
    os.link(key, third)
    assert chat.resident_csrf_key(sock, "workspace") != chat.resident_csrf_key(sock, "workspace")
    assert third.exists() and other.exists()
    # once the foreign name is gone, our own leftover is cleaned and the shared key is used again
    other.unlink()
    shared = chat.resident_csrf_key(sock, "workspace")
    assert shared == chat.resident_csrf_key(sock, "workspace")
    assert not third.exists() and stranger.exists() and pointer.is_symlink()
