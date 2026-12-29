"""Import before the app, to keep a test run out of the person's settings.

The app's choices go to a file that lasts as long as the run. It is named in
the environment so that an app the tests start as its own process uses it too.
"""

import atexit
import os
import shutil
import tempfile
from pathlib import Path

_folder = tempfile.mkdtemp(prefix="all3dscan-settings-")
atexit.register(shutil.rmtree, _folder, True)
os.environ["ALL3DSCAN_SETTINGS"] = str(Path(_folder) / "settings.ini")
