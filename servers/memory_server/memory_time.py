from datetime import datetime, timezone


def utc_now_iso() -> str:
    """以记忆记录使用的 ISO 8601 格式写入当前 UTC 时间。"""
    return datetime.now(timezone.utc).isoformat()
