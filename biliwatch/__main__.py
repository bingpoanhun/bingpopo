"""允许 ``python -m biliwatch``。"""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
