import os
import sys

from opentweaks.cli import main

if os.name == "nt":
    os.system("")  # enable ANSI colours in the classic console

sys.exit(main())
