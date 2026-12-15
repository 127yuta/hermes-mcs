"""init/check print the fixed error code instead of `failed <Type>`."""
import pytest

from mcs_standalone import __main__ as cli

from standalone_testkit import write_root


def test_connector_argument_errors_hide_values_before_any_send(monkeypatch, capsys):
    from adapters.lineworks import __main__ as lineworks

    private = "SYNTHETIC_INVALID_ARGUMENT"
    monkeypatch.setenv("COLUMNS", "40")
    for command, invalid in ((cli, ["init", "--transport", private]),
                             (lineworks, ["run", "--port", private])):
        for args in ([private], ["status", "--unknown=" + private], invalid):
            with pytest.raises(SystemExit) as caught:
                command.main(args)
            captured = capsys.readouterr()
            assert caught.value.code == 2 and "--help" in captured.err
            assert not captured.out and private not in captured.err
        with pytest.raises(SystemExit) as caught:
            command.main(["send", "--help"])
        captured = capsys.readouterr()
        help_text = "".join(captured.out.split())
        assert caught.value.code == 0 and not captured.err
        assert "実際に送信" in help_text and "標準入力" in help_text and "--to" in help_text


def test_invalid_getpass_token_prints_its_code(tmp_path, monkeypatch, capsys):
    write_root(tmp_path, env="")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: "bad token")
    assert cli.main(["init", "--root", str(tmp_path), "--transport", "discord"]) == 1
    assert capsys.readouterr().err.strip() == "standalone_credentials_invalid"
    assert not (tmp_path / "data" / "discord-credentials.json").exists()


def test_lineworks_check_prints_its_code(tmp_path, monkeypatch, capsys):
    import adapters.lineworks.__main__ as lineworks
    from adapters.lineworks.client import ClientError

    def refuse(root):
        raise ClientError("private_key_permissions")

    write_root(tmp_path)
    monkeypatch.setattr(cli.config, "transports", lambda root: ("lineworks",))
    monkeypatch.setattr(lineworks, "check", refuse)
    monkeypatch.setattr(cli, "_sdk_problem", lambda: None)
    assert cli.main(["check", "--root", str(tmp_path)]) == 1
    assert capsys.readouterr().err.strip() == "private_key_permissions"
