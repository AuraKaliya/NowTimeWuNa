"""Blender 的目标目录。主程序与独立插件复用同一套数值约束。"""

import json
from dataclasses import dataclass

from nowtime.adapters.apps.blender.nowtime_blender import check_feature, next_features
from nowtime.core.observation import DesktopError

COMMAND = "app_blender_feature"
_TITLES = {"revolve": "旋转截面", "arc": "双端弧形扫掠", "branch": "单端变径扫掠", "adjust": "局部调整"}


def _encode(spec):
    """规范化表示仅用于本地不可变计划，不把引用或授权放入模型输出。"""
    return json.dumps(spec, sort_keys=True, allow_nan=False, separators=(",", ":"), ensure_ascii=False)


def inventory(rows, count):
    """逐件验证宿主回读，拒绝重复身份、坏引用和过量数据。"""
    if not isinstance(rows, list) or len(rows) > min(4, count):
        raise DesktopError("部件数量无效。")
    result, known, seen = [], {}, set()
    try:
        for row in rows:
            if not isinstance(row, list) or len(row) != 2:
                raise ValueError
            uid, spec = row
            if type(uid) is not int or not 0 < uid < 2**63 or uid in seen:
                raise ValueError
            check_feature(spec)
            if spec["kind"] == "adjust":
                raise ValueError
            known = next_features(known, spec)
            result.append((uid, _encode(spec)))
            seen.add(uid)
    except (ValueError, TypeError, OverflowError) as exc:
        raise DesktopError("部件身份或截面无法核对。") from exc
    return tuple(result)


def _specs(output):
    """保留插件已核实的顺序，模型看不到 Blender 的本机身份。"""
    return {spec["id"]: spec for _, raw in output for spec in (json.loads(raw),)}


def guide(cap):
    """向有写入权限的当前请求提供有限构造能力和原始参数。"""
    units = f"1 内部单位等于 {cap.unit_scale:g} 米" if cap.unit_scale else "未知物理比例，不可换算实物尺寸"
    guide_text = (
        "此视口已单独授权设计一组可编辑展示部件。构造时一次规划完整作品，按可独立修改的部件分目标。"
        "先核对用户原话中所有要求的部件、数量、相对位置和不变项。每个独立实体各列一项，"
        "相似或对称的部件也要逐一给出不同 id 和朝向。不允许只给主体而省略相关部件。"
        "如果不能一次覆盖明确要求，先说明缺口，不能先做局部。"
        "id 用不超过12个汉字、字母或数字。feature 只含以下某一类字段，不重复 id。"
        "所有尺寸是场景内部单位，" + units + "。未指定尺寸由你设计协调比例，可取高度1。"
        '主体特征格式 {"kind":"revolve","profile":[[0,0.3],[1,0.4]],"wall":0.03,"base":0.05}。'
        "wall 为径向壁厚，base 为底厚。按外形自行设计 profile，每项仅有高度和半径两个数，"
        "建议4到9个截面，最多16个。第一项从0开始，之后高度严格递增，半径大于1.3倍壁厚，"
        "注意宽度是半径的两倍，先核对整件宽高比、各段长度比例和用户指定的造型再定参数。"
        "自动形成开口、内壁和连续底面。底在固定3D游标，轴向+Z。"
        "依附件用 {\"kind\":\"arc\",\"anchor\":\"主体id\",\"angle\":0,\"lo\":0.2,\"hi\":0.8,\"reach\":0.4,\"radius\":0.05}。"
        "arc 是双端弧形实心圆管。branch 是单端向外上扬的空心变径管，字段与 arc 相同并且必须增加 tip 末端外半径。"
        "lo 和 hi 是起止高度占主体全高的比例，必须从低到高。arc 上下端均在侧壁内，branch 末端可超过1。"
        "angle 是水平朝向角度（度），各件相隔至少45度。reach 为向外伸出长度，radius 为截面半径，radius 和 tip 均在主体高度的 0.005 到 0.2 倍之间。"
        "设 H 为主体最后一个截面的高度。lo*H 必须大于 radius。arc 还须满足 hi*H+radius 小于 H，"
        "(hi-lo)*H 大于 2.5 倍 radius。外伸至少 2.2 倍 radius。优先选择平缓段并给顶底留出余量。"
        "branch 外伸应足够越过外壁，接点到末端不要过陡。"
        "同批新建的主体 id 必须在依附件 requires 里。已存在的主体直接用 anchor 引用，requires 为空数组。"
        '仅改已有扫掠件时复用该件 id，feature 格式如 {"kind":"adjust","fields":{"reach":0.5}}，'
        "fields 只包含明确要改的数值字段。不可重建、改主体、改其它物体、保存、导出或保证贯通和打印。"
        "每次共享只容纳一个主体和最多三个扫掠件。不足时说明或追问，禁止用其它命令近似替代。"
    )
    if cap.output:
        guide_text += (
            "已有作品。修改时逐字复制用户消息中当前授权对象及参数里的 id 作为 items 内该项的 id，"
            "不使用格式示例中的占位名、序号或新名称。每件只填一次，requires 为 []。"
            "只改外伸用 reach，只改末端外半径用 tip。将相对增减换算成未舍入的绝对值。"
        )
    guide_text += (
        "上述片段仅说明 feature 格式，尺寸按用户要求和已有参数计算。"
        "必须输出单个合法 JSON 对象，数字小于1时补前导0，不写表达式、注释、Markdown或额外说明。"
    )
    return guide_text, list(_specs(cap.output).values())


def unpack(action):
    """单步通路仅收本机从目标生成的规范标量。"""
    try:
        if set(action) != {"type", "feature"} or action["type"] != COMMAND:
            raise ValueError
        spec = json.loads(action["feature"])
        check_feature(spec)
        if _encode(spec) != action["feature"]:
            raise ValueError
        return spec
    except (TypeError, ValueError, RecursionError) as exc:
        raise DesktopError("无效的部件操作。") from exc


def describe(action):
    """预告只展示受限的标识和操作，不解释任意文本。"""
    spec = unpack(action)
    detail = "、".join(f"{k}={v}" for k, v in spec.get("fields", {}).items())
    return f'{_TITLES[spec["kind"]]}「{spec["id"]}」{detail}'


def confirmed(before, after, spec):
    """身份、参数、其它部件、单位和权限必须与本次单项变更一致。"""
    expected = next_features(_specs(before.output), spec)
    return (after.identity == before.identity and after.revision > before.revision
            and before.writes == after.writes and before.unit_scale == after.unit_scale
            and _specs(after.output) == expected
            and [uid for uid, _ in after.output[:len(before.output)]] == [uid for uid, _ in before.output])


@dataclass(frozen=True)
class Target:
    """每步只接受原清单、合法中间状态和后续已验证的拓展。"""

    label: str
    change: str
    states: tuple
    index: int
    original_ids: tuple

    def assess(self, cap):
        """引用受插件实例约束。外部编辑、额外物体或重建都不能代替原件。"""
        if tuple(uid for uid, _ in cap.output[:len(self.original_ids)]) != self.original_ids:
            raise DesktopError("原部件已换绑。")
        actual = tuple(raw for _, raw in cap.output)
        if actual not in self.states:
            raise DesktopError("部件现场偏离方案。")
        phase = self.states.index(actual)
        if phase > self.index:
            return True, None
        if phase < self.index:
            return False, None
        return False, dict(type=COMMAND, feature=self.change)


def compile_targets(cap, items):
    """先模拟每次有限变更，整组数值与引用都可行才允许第一步。"""
    before = known = _specs(cap.output)
    original_ids = tuple(uid for uid, _ in cap.output)
    states = [tuple(raw for _, raw in cap.output)]
    changes = []
    try:
        for name, requires, feature in items:
            if not isinstance(feature, dict) or "id" in feature:
                raise ValueError("特征字段无效")
            spec = dict(feature, id=name)
            check_feature(spec)
            if spec["kind"] in ("arc", "branch") and spec["anchor"] not in before and spec["anchor"] not in requires:
                raise ValueError("需明确声明参考部件依赖")
            known = next_features(known, spec)
            changes.append(_encode(spec))
            states.append(tuple(map(_encode, known.values())))
    except (TypeError, ValueError, OverflowError) as exc:
        raise DesktopError(f"建模方案未通过预检，未提交。{exc}") from exc
    return tuple(Target(item[0], changes[i], tuple(states), i, original_ids) for i, item in enumerate(items))


def summary(cap):
    """核对整个作品后，按实际共享的几何范围报告，不声称渲染或功能可用。"""
    objects = _specs(cap.output)
    body = next(iter(objects.values()))
    height = body["profile"][-1][0]
    names = "、".join(objects)
    return (f"已回读 {len(objects)} 个部件及其求值网格（{names}）。主体高 {height:g}，腔深 {height-body['base']:g}，"
            f"径向壁厚 {body['wall']:g}（内部单位）。未保存工程。")
