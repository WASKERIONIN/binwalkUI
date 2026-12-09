"""BinwalkUI — a graphical, motion-designed shell around the Binwalk v3 engine.

Package layout:
    launcher.py   bootstrap: venv + dependency auto-install, then starts the server
    app.py        FastAPI application (REST + server-sent event streams)
    engine.py     Binwalk discovery, job runner, JSON log streaming
    preview.py    fast pure-python magic / entropy pre-pass used for live feedback
    installer.py  guided, consent-based installation of the binwalk binary
    store.py      local workspace, settings and history (no external DB)
"""

__version__ = "1.0.0"
__all__ = ["__version__"]
