# -*- coding: utf-8 -*-
# TEMPLATE-MODULE: log_kit | TEMPLATE-VER: 1.0.6
"""log_kit｜运行日志组件：RotatingFileHandler 单文件 1 MB、保留 3 个滚存（总量约 4 MB 封顶）。

日志随用户数据区存放在 `%LOCALAPPDATA%\\<APP_ID>\\logs\\`，托盘菜单提供「打开日志目录」直达。
初始化与写入全部采用 fail-safe 策略：任何目录不可建或文件占用异常均退化为 `NullHandler`
并将原因记录在 `LAST_INIT_ERROR`，绝不阻断主流程。
"""
import os
from pathlib import Path

try:
    from template.appconfig import APP_ID
except ImportError:
    from appconfig import APP_ID

LOG_MAX_BYTES = 1 << 20      # 1 MB per file
LOG_BACKUPS = 3              # <app>.log.1 ... .3

_logger = None
# 最近一次初始化失败的原因（成功为空串）。工具想在崩溃日志里交代“日志为什么没写”时读它；
# 不读也不影响任何行为——初始化失败已退化为 NullHandler，绝不把主流程弄死。
LAST_INIT_ERROR = ""

def get_logger(log_dir):
    global _logger, LAST_INIT_ERROR
    log_dir = Path(log_dir)
    if _logger is None:
        import logging
        from logging.handlers import RotatingFileHandler

        lg = logging.getLogger(APP_ID)
        if not lg.handlers:
            handler = None
            try:
                log_dir.mkdir(parents=True, exist_ok=True)
                try:
                    handler = RotatingFileHandler(
                        log_dir / (APP_ID + ".log"),
                        maxBytes=LOG_MAX_BYTES,
                        backupCount=LOG_BACKUPS,
                        encoding="utf-8",
                    )
                except Exception:
                    # 升级窗口期另一实例还开着日志文件时改名会失败（Windows）：
                    # 宁可这一轮不滚，也不要因为日志装不上而启动失败（reme-helper 语义，1.0.2 沉淀）
                    handler = logging.FileHandler(
                        log_dir / (APP_ID + ".log"), encoding="utf-8")
            except Exception as exc:
                # 1.0.5：目录不可建 / 两次打开都失败（文件被另一实例占用等）也绝不外抛，
                # 退化为 NullHandler；启动继续，原因留给 LAST_INIT_ERROR 与调用方自报。
                LAST_INIT_ERROR = "%s: %s" % (type(exc).__name__, exc)
                handler = logging.NullHandler()
            try:
                handler.setFormatter(
                    logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            except Exception:
                pass
            lg.addHandler(handler)
            lg.setLevel(logging.INFO)
            lg.propagate = False
        _logger = lg
    return _logger

def make_logger(log_dir):
    """返回 `(log, open_log_dir)` 两个闭包，工具初始化时调用一次。

    `log(*parts)` 采用 print 可变参形态（空格拼接），与 `update_helper` / `tray_kit` 保持一致。
    """
    log_dir = Path(log_dir)
    logger = get_logger(log_dir)

    def log(*parts):
        try:
            logger.info(" ".join(str(part) for part in parts))
        except Exception:
            pass

    def open_log_dir():
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            os.startfile(str(log_dir))  # noqa: S606
        except Exception:
            # 1.0.5：目录不可建/系统没注册打开程序时也不能在产品里抛异常
            pass

    return log, open_log_dir
