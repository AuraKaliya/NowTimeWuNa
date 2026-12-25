"""偏好读写与角色验证，依赖安装配置独立管理。"""

from nowtime.application.ports.registry import resolve


def load():
    """读取用户偏好并应用已有的格式校验。"""
    return resolve("settings").Settings.load()


def save(preferences, path):
    """只写当前用户指定的偏好文件，失败交由调用者处理。"""
    preferences.save(path)


def validate_character(path):
    """只读检查候选角色资源。"""
    return resolve("settings").validate_rig(path)
