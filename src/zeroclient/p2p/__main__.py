"""
P2P module entry point for CLI.
"""

import asyncio
import sys

from .cli import main

if __name__ == "__main__":
    asyncio.run(main())
