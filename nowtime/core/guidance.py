"""版本化软件工作流。检索只给出指导，不产生动作或扩大当前权限。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Workflow:
    """关键词、适用范围、步骤与完成判据均来自项目内固定资料。"""

    name: str
    keywords: tuple[str, ...]
    procedure: str
    evidence: str


@dataclass(frozen=True)
class Knowledge:
    """版本匹配由声明者负责。同名不同版本不沿用过期经验。"""

    provider: str
    edition: str
    majors: tuple[int, ...]
    workflows: tuple[Workflow, ...]

    def select(self, cap, query):
        """优先命中当前问题，最多附加两个步骤说明。"""
        if cap.provider != self.provider or cap.version[0] not in self.majors:
            return ()
        query = query.casefold()
        matches = tuple(flow for flow in self.workflows if not query or any(
            token.casefold() in query for token in flow.keywords))
        ranked = sorted(matches, key=lambda flow: -sum(
            token.casefold() in query for token in flow.keywords))
        return tuple({"流程": flow.name, "做法": flow.procedure, "核验": flow.evidence}
                     for flow in ranked[:2])
