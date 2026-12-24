"""The script on made-up people, in a temporary folder: python3 demo.py"""
import datetime as dt
import os
import tempfile
from pathlib import Path

import build_crm
from test_build_crm import HERE, make_life

with tempfile.TemporaryDirectory() as home:
    make_life(Path(home))
    os.environ["HOME"] = home  # so that ~/Library is the made-up one
    build_crm.main(["--config", str(HERE / "crm_private.example.json")], today=dt.date(2026, 3, 1))
