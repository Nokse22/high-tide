# LOG_TO_FILE=1 keeps High Tide's log in its cache folder. It stopped High Tide from
# starting.

import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import support  # noqa: F401

from high_tide.lib import utils


class LogFileTest(unittest.TestCase):
    def test_the_log_is_written(self):
        folder = utils.CACHE_DIR = Path(tempfile.mkdtemp())
        root = logging.getLogger()
        before = root.handlers[:]
        root.handlers.clear()
        try:
            with mock.patch.dict(os.environ, {"LOG_TO_FILE": "1", "LOG_LEVEL": "INFO"}):
                utils.setup_logging()
            logging.getLogger("test").info("hello")
        finally:
            for handler in root.handlers:
                handler.close()
            root.handlers[:] = before
        self.assertIn("hello", (folder / "high-tide.log").read_text())


if __name__ == "__main__":
    unittest.main()
