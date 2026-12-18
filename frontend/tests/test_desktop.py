"""Use native dialog stubs with real temporary files and no GUI event loop."""
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from webview import FileDialog

from frontend.desktop import choose_solidity, save_diff


@pytest.fixture
def session():
    return SimpleNamespace(lock=RLock())


def window(selection):
    return SimpleNamespace(create_file_dialog=Mock(return_value=selection))


def test_cancel_dialog(session):
    assert not save_diff(window(None), session, b"patch", lambda: True)
    assert choose_solidity(window(())) is None


@pytest.mark.parametrize("filename", ["review", "review.diff"])
def test_save_new_diff_preserves_bytes(session, tmp_path, filename):
    dialog = window(str(tmp_path / filename))
    patch = b"--- a/app.py\n+++ b/app.py\n-old\n+new\n"
    assert save_diff(dialog, session, patch, lambda: True)
    assert dialog.create_file_dialog.call_args.args == (FileDialog.SAVE,)
    assert (tmp_path / "review.diff").read_bytes() == patch


@pytest.mark.parametrize("symlink", [False, True])
def test_preserve_existing_target(session, tmp_path, symlink):
    existing = tmp_path / "existing.diff"
    existing.write_bytes(b"keep")
    selected = existing
    if symlink:
        selected = tmp_path / "alias.diff"
        selected.symlink_to(existing)
    with pytest.raises(FileExistsError):
        save_diff(window((str(selected),)), session, b"new", lambda: True)
    assert existing.read_bytes() == b"keep"
    assert selected.is_symlink() == symlink


def test_recheck_approval_after_dialog(session, tmp_path):
    destination = tmp_path / "revoked.diff"
    approved = True

    def revoke(*args, **kwargs):
        nonlocal approved
        approved = False
        return str(destination)

    dialog = SimpleNamespace(create_file_dialog=revoke)
    assert not save_diff(dialog, session, b"patch", lambda: approved)
    assert not destination.exists()


def test_single_solidity_selection(tmp_path):
    source = tmp_path / "Token.sol"
    source.write_bytes(b"contract Token {}\n")
    dialog = window((str(source),))
    assert choose_solidity(dialog) == (source.name, source.read_bytes())
    args, kwargs = dialog.create_file_dialog.call_args
    assert args == (FileDialog.OPEN,)
    assert kwargs["allow_multiple"] is False
    with pytest.raises(ValueError):
        choose_solidity(window([str(source), str(source)]))
