# -*- coding: utf-8 -*-
"""催客写作 —— 程序入口。

纯本地单机小说写作软件：作品内容只保存在本机 JSON 文件中，没有账号体系，
开发者侧不收集也不上传任何用户数据。会发起网络请求的只有两处，且都要用户先动手：
WebDAV 备份需自行填写地址与应用密码；更新与公告检查只读远端 JSON，不自动下载安装。

运行方式：
    python main.py
"""
from __future__ import annotations

import sys

from app import startup_trace

from PySide6.QtCore import QLibraryInfo, Qt, QTimer, QTranslator
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from app import config
from app.single_instance import InstanceActivator, InstanceLock
from app.storage import Storage

startup_trace.mark("imports")

# v1.5.1：窗口版没有 stderr，未捕获异常写入 <数据目录>\logs\error.log。
# 安装失败或写日志失败都不能影响启动。
try:
    from app import error_log

    error_log.install(config.DATA_DIR)
except Exception:   # noqa: BLE001
    pass


def main() -> int:
    """创建应用、载入本地数据并显示主窗口。"""
    # 高分屏缩放：保持小数倍缩放，避免界面在 125% / 150% 下变糊
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName(config.APP_NAME)
    app.setApplicationDisplayName(config.APP_NAME)
    app.setOrganizationName(config.ORG_NAME)
    app.setApplicationVersion(config.APP_VERSION)
    app.setWindowIcon(QIcon(str(config.ASSETS_DIR / "app_icon.ico")))

    # Fusion 风格在各平台表现一致，也方便自定义 QSS 主题
    app.setStyle("Fusion")
    app.setFont(QFont(config.DEFAULT_FONT_FAMILY, 10))
    startup_trace.mark("qapp")

    # Qt 自带组件（QFileDialog / QInputDialog 等）的按钮与文案翻译为中文
    translations_path = QLibraryInfo.path(QLibraryInfo.TranslationsPath)
    for name in ("qtbase_zh_CN", "qt_zh_CN"):
        translator = QTranslator(app)
        if translator.load(name, translations_path):
            app.installTranslator(translator)

    # 同一数据目录只允许一个写入进程：两个窗口并存时，退出/自动保存的
    # 整份 library.json 回写会把另一进程刚保存的时间轴事件覆盖掉。
    # 数据安全仍由 InstanceLock 负责；InstanceActivator 只负责让第二次启动
    # 把已有窗口带到前台后安静退出，而不是弹“已在运行”就结束。
    lock = InstanceLock(config.DATA_DIR)
    activator = InstanceActivator(config.DATA_DIR)
    window_holder: dict = {}

    def _bring_to_front() -> None:
        """把主窗口从最小化/后台恢复到最前面；窗口还没建好就先挂起请求。"""
        window = window_holder.get("window")
        if window is None:
            window_holder["pending_activate"] = True
            return
        window_holder["pending_activate"] = False
        state = window.windowState()
        if state & Qt.WindowMinimized:
            window.setWindowState(state & ~Qt.WindowMinimized)
        window.show()
        window.raise_()
        window.activateWindow()

    activator.activated.connect(_bring_to_front)

    if not lock.acquire():
        if lock.failure == "unwritable":
            # v1.5.3：只读数据目录同样会让 tryLock 失败，不能误报成“已在运行”
            QMessageBox.warning(
                None,
                "数据目录不可写",
                "无法写入数据目录：\n"
                f"{config.DATA_DIR}\n\n"
                "这不是「程序已在运行」，而是当前目录没有写入权限"
                "（或所在磁盘只读、空间已满）。\n\n"
                "请检查该目录的权限，或在设置中更换到一个可写的数据目录后重试。",
            )
        elif activator.notify_existing():
            # 已有实例正在使用同一数据目录：把它的窗口唤到前台，本进程安静退出
            return 0
        else:
            # 唤起失败（例如运行中的是旧版本）时保留原来的提示，避免用户以为没反应
            pid = lock.holder_pid()
            QMessageBox.warning(
                None,
                "催客写作已在运行",
                "检测到另一个「催客写作」正在使用同一数据目录：\n"
                f"{config.DATA_DIR}\n\n"
                + (f"占用进程 PID：{pid}\n\n" if pid else "")
                + "为避免两个窗口互相覆盖数据，本次启动已退出。\n"
                "请先关闭已打开的窗口，再重新启动。",
            )
        return 1
    app.aboutToQuit.connect(lock.release)
    # 第一个实例开始接收唤起请求；监听失败只意味着无法唤起，不影响正常使用
    activator.listen()
    startup_trace.mark("lock")

    storage = Storage()
    settings = storage.load_settings()
    startup_trace.mark("storage")
    startup_trace.dump("boot")

    if getattr(settings, "boot_animation", True):
        # 启动动画与主窗口初始化并行：先让莲花首帧上屏，下一事件循环节拍再构造主窗口。
        from app.ui.boot_lotus import BootSequence
        from app.ui.theme import build_theme

        boot = BootSequence(build_theme(settings), settings.mode == "dark")
        boot.start()

        def _build_main_window() -> None:
            # 主窗口整棵 UI 依赖（characters / dialogs / widgets 等约 200ms 导入）
            # 放在莲花首帧之后，让动画先上屏
            from app.ui.main_window import MainWindow

            window = MainWindow(storage)
            window_holder["window"] = window
            boot.mark_ready(window)
            # v1.9.3：重启后自动打开上次的作品并恢复光标 / 滚动位置
            QTimer.singleShot(0, window.restore_last_session)
            # 启动过程中又点了一次程序：窗口就绪后立刻置前
            if window_holder.get("pending_activate"):
                QTimer.singleShot(0, _bring_to_front)

        QTimer.singleShot(0, _build_main_window)
    else:
        # 关闭动画时零额外开销
        from app.ui.main_window import MainWindow

        window = MainWindow(storage)
        window_holder["window"] = window
        window.show()
        # v1.9.3：重启后自动打开上次的作品并恢复光标 / 滚动位置
        QTimer.singleShot(0, window.restore_last_session)
        if window_holder.get("pending_activate"):
            QTimer.singleShot(0, _bring_to_front)

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
