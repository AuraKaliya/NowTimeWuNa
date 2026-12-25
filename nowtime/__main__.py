"""开发命令和桌面启动器共用的模块入口。"""

import sys

from nowtime.bootstrap import run


def main():
    """启动已装配的桌面应用并返回退出码。"""
    return run()


if __name__ == "__main__":
    sys.exit(main())
