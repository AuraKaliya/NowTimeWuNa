"""从授权窗口的最新观察提取只读线索，不持有执行入口。"""

from nowtime.application.ports.registry import resolve


def scope(session, frame, after):
    """只认领当前授权、已采样的单窗对象。组合、跟随和音画工具另有执行协议。"""
    src = session.source
    if (not session.options.autonomous or not src or src.monitor or src.follow or src.peers
            or session.closed.is_set() or session.stale or not frame or frame.version != session.latest_version
            or not frame.snapshot or frame.created <= after or not session.owns(frame.snapshot) or frame.snapshot.created <= after):
        return None
    return session.collaboration.scoped(frame.snapshot)


def professional(snap):
    """从单一来源绑定实际适配器。"""
    if not snap or len(snap.capabilities) != 1:
        return None
    cap, = snap.capabilities
    if cap.paused or cap.yielded:
        return None
    for plugin in resolve("actions").objects.plugins:
        if cap.provider == plugin.name:
            return snap, cap, plugin


def observation(session, frame, words, after, *, cfg=None):
    """从已授权的只读观察返回本轮事实，不把临时语音写入历史或发送给模型。"""
    snap = scope(session, frame, after)
    info = professional(snap)
    if (snap and (info or not snap.capabilities) and not session.options.native
            and not session.options.visual_explore and isinstance(getattr(cfg, "skills", None), list) and cfg.skills):
        from nowtime.application.skills.library import mentioned
        if clue := mentioned(cfg, snap, words):
            return clue
    if info:
        snap, cap, plugin = info
        lookup = getattr(plugin, "live_summary", None)
        if lookup:
            return lookup(cap, words)
