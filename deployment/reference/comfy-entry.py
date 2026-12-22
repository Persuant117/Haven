"""Start ComfyUI from its own code directory using the existing interpreter."""

import os
from pathlib import Path
import runpy
import sys

code_root = Path(sys.argv.pop(1)).resolve(strict=True)
entry = code_root / "main.py"
os.chdir(code_root)
sys.path.insert(0, str(code_root))
runpy.run_path(str(entry), run_name="__main__")
