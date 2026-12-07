#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""运行时环境识别：区分 PyInstaller、Nuitka 与源码布局的数据根目录。"""

import sys
from pathlib import Path


def is_pyinstaller():
    """判断当前进程是否由 PyInstaller 打包运行。

    Returns:
        bool: 存在 ``sys.frozen`` 或 ``sys._MEIPASS`` 时为 True。
    """
    return bool(getattr(sys, 'frozen', False) or hasattr(sys, '_MEIPASS'))


def is_nuitka():
    """判断当前模块是否由 Nuitka 编译运行。

    Nuitka 编译本模块时会注入全局 ``__compiled__``，不设置
    ``sys.frozen`` 或 ``sys._MEIPASS``。

    Returns:
        bool: 当前模块由 Nuitka 编译时为 True。
    """
    return '__compiled__' in globals()


def is_frozen():
    """判断当前进程是否运行在任一冻结包内。

    Returns:
        bool: PyInstaller 或 Nuitka 打包运行时为 True。
    """
    return is_pyinstaller() or is_nuitka()


def bundle_root():
    """返回只读数据文件的打包根目录。

    PyInstaller 使用 ``sys._MEIPASS``；Nuitka onefile 的数据位于主模块
    ``__file__`` 指向的临时解包目录；源码运行时回退到仓库根目录。

    Returns:
        Path: 静态资源与 Helper 等只读数据所在的根目录。
    """
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        return Path(meipass)
    if is_nuitka():
        main_file = getattr(sys.modules.get('__main__'), '__file__', None)
        if main_file:
            return Path(main_file).resolve().parent
    return Path(__file__).resolve().parents[2]
