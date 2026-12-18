"""Native dialogs and lifetime of the owner and reviewer windows."""
from base64 import b64encode
from hashlib import sha256
from pathlib import Path

import webview

from .bridge import Bridge
from .session import Session, read_solidity
from .share import BoardRoom

UI = Path(__file__).parent / "ui"


def render_html():
    def read(name):
        return (UI / name).read_text(encoding="utf-8")

    # pywebview resolves native promises via evaluate_js. Only our hashed
    # script is allowed to start, with no external resources or network.
    script = read("board.js")
    digest = b64encode(sha256(script.encode()).digest()).decode()
    return (read("index.html").replace("/* STYLE */", read("style.css"))
            .replace("BOARD_HASH", digest).replace("/* SCRIPT */", script))


def selected_path(selection):
    if not selection:
        return None
    if isinstance(selection, (list, tuple)):
        if len(selection) != 1:
            raise ValueError("Select exactly one file.")
        selection = selection[0]
    return Path(selection)


def choose_solidity(window):
    path = selected_path(window.create_file_dialog(
        webview.FileDialog.OPEN, allow_multiple=False, file_types=("Solidity files (*.sol)",)))
    return read_solidity(path) if path else None


def save_diff(window, session, patch, still_valid):
    path = selected_path(window.create_file_dialog(
        webview.FileDialog.SAVE, save_filename="aegis.diff", file_types=("Patch (*.diff)",)))
    if not path:
        return False
    if path.suffix.lower() != ".diff":
        path = path.with_name(path.name + ".diff")
    with session.lock:
        if not still_valid():
            return False
        # Exclusive creation also guards pre-existing symlinks and other project files.
        with path.open("xb") as output:
            output.write(patch)
    return True


def launch(engine, *, demo=False, invitation=None):
    page = render_html()
    session = Session(engine, demo=demo)
    room = BoardRoom(session)
    try:
        if invitation:
            peer = room.join(invitation)
            webview.create_window("AEGIS · Remote review", html=page, js_api=peer,
                                  width=1080, height=800, min_size=(720, 560))
        else:
            api = Bridge("owner", session)
            owner = webview.create_window("AEGIS · Review workspace", html=page, js_api=api,
                                          width=1360, height=900, min_size=(740, 580))
            children = []

            def open_reviewer():
                reviewer = Bridge("reviewer", session)
                child = webview.create_window("AEGIS · Reviewer", html=page, js_api=reviewer,
                                              width=1100, height=780, min_size=(720, 560))
                if not child:
                    return False
                children.append(child)

                def release():
                    if child in children:
                        children.remove(child)
                        session.release_reviewer(reviewer)

                child.events.closed += release
                if child.events.closed.is_set():
                    release()
                    return False
                return True

            def close_children():
                for child in list(children):
                    child.destroy()

            owner.events.closed += close_children
            session.open_reviewer = open_reviewer
            session.choose_file = lambda: choose_solidity(owner)
            session.save_patch = lambda patch, valid: save_diff(owner, session, patch, valid)
            session.invite = room.invite
        webview.start(http_server=False, debug=False)
    finally:
        room.close()
        session.close()
