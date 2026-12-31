# 从仓库根目录启动 Astropy 指向计算工具，复用调度器的坐标转换逻辑。
"""Command-line entry point for the scheduler's Astropy pointing calculator."""

from ocs_scheduler.astronomy.pointing import main

if __name__ == "__main__":
    main()
