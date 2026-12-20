"""`python -m ui` starts the Streamlit app (same command in Docker and on any OS)."""

import os
import sys
from pathlib import Path

from streamlit.web.cli import main

if __name__ == "__main__":
    sys.argv = [
        "streamlit", "run", str(Path(__file__).with_name("app.py")),
        "--server.port", os.environ.get("UI_PORT", "8501"),
        "--server.address", "0.0.0.0",  # noqa: S104 (container service)
        "--server.headless", "true",
        "--browser.gatherUsageStats", "false",
    ]  # fmt: skip
    main()
