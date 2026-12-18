"""Start the local webview. Demo fixtures are never a production fallback."""
import argparse
from getpass import getpass


def main():
    parser = argparse.ArgumentParser(description="AEGIS review dashboard")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo-ui", action="store_true", help="Run offline with synthetic test data")
    mode.add_argument("--join", action="store_true", help="Join a private data-only board as reviewer")
    args = parser.parse_args()
    engine = invitation = None
    if args.join:
        invitation = getpass("Paste the five-minute board invitation: ").strip()
        if not invitation:
            parser.error("An invitation is required.")
    elif args.demo_ui:
        from .tests.fake_engine import FakeEngine
        engine = FakeEngine()
    else:
        try:
            from backend.api import Engine
        except ModuleNotFoundError as exc:
            if exc.name not in ("backend", "backend.api"):
                parser.error(f"Install the agent service dependencies. Missing {exc.name}.")
            parser.error("backend.api.Engine is unavailable. Use the integrated checkout or "
                         "explicitly run python -m frontend --demo-ui for offline test data.")
        engine = Engine()
    from .desktop import launch
    try:
        launch(engine, demo=args.demo_ui, invitation=invitation)
    except ValueError as exc:
        if args.join:
            parser.error("Could not join this board. Check that the invitation is valid.")
        raise exc


if __name__ == "__main__":
    main()
