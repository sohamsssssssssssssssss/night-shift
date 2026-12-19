"""Serialize night stages, including a surviving Python child after Node dies."""

import fcntl
import os
from pathlib import Path

from nightshift.case import main


if __name__ == '__main__':
    with Path(os.environ['NIGHTSHIFT_LOCK']).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        main()
