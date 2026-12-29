"""Run the persistent virtual station from the repository root."""

import sys

from ocs_scheduler.main import main

if __name__ == "__main__":
    sys.argv.insert(1, "simulate")
    main()
