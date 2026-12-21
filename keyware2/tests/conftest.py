"""Make `python -m pytest keyware2/tests -q` work from the repo root
(the documented command): test modules import the keyware2 package,
which lives at the root, not inside the tests folder."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
