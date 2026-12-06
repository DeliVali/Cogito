"""What `blender --python` runs in the person's Blender when the tool opens it: puts this
package on the path and starts live mode (`live.py`) on the folder named after `--`.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inblender import live  # noqa: E402

if "--" in sys.argv and len(sys.argv) > sys.argv.index("--") + 1:
    live.start(sys.argv[sys.argv.index("--") + 1])
