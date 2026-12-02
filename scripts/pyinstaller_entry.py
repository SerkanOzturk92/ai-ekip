"""Entry point for the PyInstaller build (ai-team.exe)."""
import sys

from ai_team.cli import main

if __name__ == "__main__":
    sys.exit(main())
