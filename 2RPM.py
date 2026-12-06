#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sys
import argparse
import logging
from collections.abc import Mapping

from modules.cli_update_verify import handle_early
from modules.config import load_config
from modules.logger import setup_default_logging, setup_logging
from modules.logger import screenshot_logging
from modules.monitor import monitor_processes
from modules.screenshot.cli import parse_screenshot_args, run_screenshot_cli
from modules.screenshot.retention import cleanup_retention
from modules.screenshot.retention import parse_policy
from modules.screenshot.retention import runtime_context
from modules.spinner import spinner_phase, notify_fail
from modules.utils import get_program_directory
from modules.version import VERSION, print_info

# 默认配置文件名
DEFAULT_CONFIG_FILE = 'config.yaml'

# 截图调试子命令关键字
SCREENSHOT_COMMAND = 'screenshot'

# 全局变量
CONFIG = {}
LOGGER = logging.getLogger(__name__)


def _is_screenshot_command():
    """判断命令是否确为截图调试子命令。

    仅当首个命令参数为 screenshot 且其后紧跟以 - 开头的选项时才分流，
    避免裸用 "2RPM.py screenshot" 时丢失既有的位置配置解析。

    Returns:
        bool: 形如 "2RPM.py screenshot --source ..." 时为 True。
    """
    return (
        len(sys.argv) > 2
        and sys.argv[1] == SCREENSHOT_COMMAND
        and isinstance(sys.argv[2], str)
        and sys.argv[2].startswith('-')
    )


def parse_args():
    """解析命令行参数。

    Returns:
        argparse.Namespace: 命令行参数命名空间。
    """
    LOGGER.info("解析命令行参数")
    parser = argparse.ArgumentParser(description='2RPM V4')
    # 位置参数：支持文件关联或拖拽方式打开配置文件
    parser.add_argument('config_path', nargs='?', default=None, help=argparse.SUPPRESS)
    parser.add_argument(
        '-c', '-C', '-config', '-Config', '--config', '--Config',
        default=None,
        help="指定配置文件路径，示例 -c C:\\path\\config.yaml",
    )
    args = parser.parse_args()
    LOGGER.info(f"命令行参数解析结果: {args}")
    return args


def main():
    """主函数。

    含自更新只读验证参数时先完成校验并退出；首个命令参数为 screenshot
    时进入截图调试分流，否则初始化程序、加载配置、设置日志，并运行主监视器。
    """
    global CONFIG, LOGGER

    early_exit = handle_early(sys.argv[1:])
    if early_exit is not None:
        sys.exit(early_exit)

    if _is_screenshot_command():
        screenshot_args = parse_screenshot_args(sys.argv[2:])
        program_dir = get_program_directory()
        sys.exit(run_screenshot_cli(
            screenshot_args, program_dir,
            logging_scope=screenshot_logging(program_dir)))

    print_info()
    
    # 初始化基本日志配置
    setup_default_logging()
    LOGGER = logging.getLogger(__name__)
    LOGGER.info(f"版本号: {VERSION}")

    # 初始化阶段（参数解析→路径处理→配置加载→日志配置）以 spinner 包裹
    with spinner_phase("程序正在初始化...") as sp:
        # 解析命令行参数
        args = parse_args()
        # 计算程序根目录（使用当前工作目录）
        program_dir = get_program_directory()

        # 配置文件路径优先级：位置参数（文件关联/拖拽） > -c 选项 > 默认值
        if args.config_path is not None:
            config_name = args.config_path
            user_specified = True
        elif args.config is not None:
            config_name = args.config
            user_specified = True
        else:
            config_name = DEFAULT_CONFIG_FILE
            user_specified = False

        # 处理配置文件路径，自动添加 .yaml 扩展名（如果没有提供）
        if not config_name.endswith('.yaml') and not config_name.endswith('.yml'):
            config_name += '.yaml'

        # 绝对路径（拖拽/关联打开）原样使用，相对路径基于程序目录拼接
        if os.path.isabs(config_name):
            config_file = config_name
        else:
            config_file = os.path.join(program_dir, config_name)

        # 加载配置（异常由函数内部处理，未处理异常将升至顶层捕获）
        CONFIG = load_config(config_file, spinner=sp, is_user_specified=user_specified)
        LOGGER.info("配置已加载")

        # 运行上下文只保存程序根与净化的配置 stem，不进入模板或配置回写
        CONFIG['_runtime'] = runtime_context(program_dir, config_file)

        # 设置日志
        setup_logging(CONFIG, config_file)

        # 启动时按保留策略执行一次整日期目录清理（关闭时不触碰磁盘）
        push_section = CONFIG.get('push')
        screenshot_section = (
            push_section.get('screenshot')
            if isinstance(push_section, Mapping) else None
        )
        retention = (
            screenshot_section.get('retention')
            if isinstance(screenshot_section, Mapping) else None
        )
        policy = parse_policy(retention)
        for warning in policy.warnings:
            LOGGER.warning('%s', warning)
        try:
            cleanup_warnings = cleanup_retention(program_dir, policy)
        except Exception:
            cleanup_warnings = ('截图清理失败：已跳过本次清理',)
        for warning in cleanup_warnings:
            LOGGER.warning('%s', warning)
        sp.done("程序初始化完成。")

    # 退出码：正常结束为 0，异常或手动终止为 1
    exit_code = 0
    try:
        # 运行主监视器
        LOGGER.info("初始化结束，正在运行主程序")
        monitor_processes(
            CONFIG,
            config_dir=os.path.dirname(os.path.abspath(config_file)),
        )
        LOGGER.info("主程序已结束运行")
    except KeyboardInterrupt:
        notify_fail("捕捉到 Ctrl+C，程序被手动终止")
        exit_code = 1
    except Exception as e:
        notify_fail(f"程序出现异常: {e}", exc_info=True)
        exit_code = 1
    sys.exit(exit_code)


if __name__ == '__main__':
    main()
