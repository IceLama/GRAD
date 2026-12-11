"""Entry script of the PyInstaller bundle (`packaging/grad.spec`): starts GRAD like the `grad` command."""

import sys

from grad.ui.app import main

if __name__ == "__main__":
    sys.exit(main())
