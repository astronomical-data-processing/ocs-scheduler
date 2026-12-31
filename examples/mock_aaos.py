# 从仓库根目录启动虚拟 AAOS，将命令行参数转交给模拟器。
"""Run the persistent virtual station from the repository root."""

import sys

from ocs_scheduler.main import main

if __name__ == "__main__":
    sys.argv.insert(1, "simulate")
    main()
