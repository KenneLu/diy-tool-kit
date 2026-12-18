# TEMPLATE-MODULE: log_kit | TEMPLATE-VER: 1.0.6
from .log_kit import *  # noqa: F401,F403

# 删除 `import *` 绑定的初始空串快照，通过 __getattr__ 实时读取实现模块的 LAST_INIT_ERROR。
globals().pop("LAST_INIT_ERROR", None)


def __getattr__(name):
    from . import log_kit as _impl

    if name == "LAST_INIT_ERROR":
        return getattr(_impl, name)
    raise AttributeError("module %r has no attribute %r" % (__name__, name))


def last_init_error():
    """实时读取最近一次日志初始化失败原因（空串表示正常）。"""
    from . import log_kit as _impl

    return getattr(_impl, "LAST_INIT_ERROR", "")
