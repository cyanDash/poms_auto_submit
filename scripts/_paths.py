"""Puts every folder under scripts/ on sys.path, so modules import each other
by plain name (`import state`) wherever they sit. Import it first in an entry
point; test/conftest.py does. Module names must stay unique across folders."""

import os
import sys

_SCRIPTS = os.path.dirname(os.path.abspath(__file__))
for _name in sorted(os.listdir(_SCRIPTS)):
    _path = os.path.join(_SCRIPTS, _name)
    if os.path.isdir(_path) and not _name.startswith(("_", ".")) and _path not in sys.path:
        sys.path.append(_path)
