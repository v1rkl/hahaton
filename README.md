# AEGIS

AEGIS is a desktop review dashboard for code findings, patch verification and Fuji transaction evidence.

## Run the integrated dashboard

Start in a checkout with `backend/`, `frontend/` and `demo_project/`. On macOS, use a graphical session and [uv](https://docs.astral.sh/uv/). From the repository root, create a Python 3.12 environment once, then activate it before each session.

```bash
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -r backend/requirements.txt -r frontend/requirements.txt
python -m frontend
```

Choose **Local project → ALERT-PATH → Local rule**. In **Web3**, choose **Run recorded Fuji**. Return to **GitHub → Test with this project**. The bundled example should improve from 5/7 to 7/7. This uses the real Engine and a recorded transaction. It requires no API keys, microphone or wallet.

Use `python -m frontend --demo-ui` only for the separate synthetic UI demo. See the [dashboard guide](frontend/README.md) for platform requirements and the [demo checklist](docs/demo.md) for two-window review.

## Run the offline tests

Use the activated Python environment and Node 22.

```bash
python -m pytest backend/tests frontend/tests -q
node --test frontend/tests/board.test.cjs
```

The [interface contract](docs/interface.md) describes how the Python bridge calls the Engine.
