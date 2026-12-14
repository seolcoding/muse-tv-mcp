# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "pytest", "pytest-asyncio",
#   "fastapi", "uvicorn", "pychromecast", "httpx", "androidtvremote2", "yt-dlp[default]", "aiowebostv", "mcp>=2", "pydantic",
# ]
# ///
"""기기 없이 도는 테스트. 실행: uv run tests/run.py  (인자는 pytest 로 넘어간다. 예: uv run tests/run.py -k watch)"""
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.exit(pytest.main([str(HERE), "-q", "-p", "no:cacheprovider", "-o", "asyncio_mode=auto",
                      "-o", "asyncio_default_fixture_loop_scope=function", *sys.argv[1:]]))
