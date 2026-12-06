"""What `blender --python` runs: puts this package on the path and hands over the job.

Blender runs the file as a script, with no package around it, so the folder that holds
`inblender` is added to the path first.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from inblender import actions  # noqa: E402

actions.main(sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else [])
