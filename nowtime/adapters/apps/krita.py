"""Krita 文档视图的标题约定。只识别原文件名与大小之后的未保存标记。"""

import re


def modified_title(before, after):
    """大小、文档、应用后缀必须逐字一致。不能用相似文件名重新绑定。"""
    # 观测层会折叠标题中的连续空白，兼容原始标题和折叠后的标题。
    if not before.endswith(" - Krita"):
        return False
    match = re.fullmatch(r"(.+ \([^()]{1,24} [KMGT]iB\)) {1,2}- Krita", before)
    return bool(match and match[1] + " * - Krita" == after)
