# ============================================================
# 锋卫 AI 审单系统
# 作者：锋卫
# 创建日期：2026-04-01
# ============================================================

"""锋卫 AI 审单 · Agent 后端包。"""

# langgraph-api 0.18.x 把控制台 structlog 时间戳硬编码为 UTC（见
# langgraph_api/logging.py 的 TimeStamper(fmt="iso", utc=True)），比本机
# UTC+8 少 8 小时。业务日志 llm_calls.log 用 datetime.now().astimezone()，
# 本身正确，不动。这里只在包初始化时把框架的共享处理器换成本地时区，
# 不改第三方文件、不改启动脚本；框架升级后若结构变化则静默退回 UTC，
# 只影响显示，不影响功能。
def _localize_log_timezone() -> None:
    try:
        import structlog
        from langgraph_api import logging as lg

        for i, proc in enumerate(lg.shared_processors):
            if isinstance(proc, structlog.processors.TimeStamper):
                lg.shared_processors[i] = structlog.processors.TimeStamper(
                    fmt="iso", utc=False
                )
                # structlog.configure() 在框架启动时已把共享列表展开成自己的
                # 处理器链，必须重新配置才能覆盖 structlog 直出的那一支。
                structlog.configure(
                    processors=[
                        structlog.stdlib.filter_by_level,
                        *lg.shared_processors,
                        structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
                    ],
                    logger_factory=structlog.stdlib.LoggerFactory(),
                    wrapper_class=structlog.stdlib.BoundLogger,
                    cache_logger_on_first_use=True,
                )
                break
    except Exception:
        pass


_localize_log_timezone()
