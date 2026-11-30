"""Call the checkout's public API without installing packages inside the sandbox."""

import json
import sys
from pathlib import Path
from types import ModuleType

# Git omits the version-only module generated at wheel build time.
metadata = ModuleType("humanize._version")
metadata.__version__ = "offline-benchmark"
sys.modules[metadata.__name__] = metadata
sys.path.insert(0, str(Path.cwd() / "src"))
from humanize import fractional

print(json.dumps([fractional(value) for value in json.loads(sys.argv[1])]))
