"""逐步操作的来源、动态值与顺序校验。只检查用户授权，不替模型选择菜单或生成操作。"""

import re


PRIVATE = re.compile(r"密码|密钥|验证码|口令|令牌|银行卡|账号|password|api[ _-]?key|token|bearer|sk-[\w-]+", re.I)
QUOTE = re.compile(r'「([^「」\n]+)」|“([^“”\n]+)”|"([^"\n]+)"')
NEVER = re.compile(r"禁止|不要(?!覆盖)|不许|不得|不准|无需|别(?:再|把|将|动|写|复制|移动|勾选|输入)|不能|如果|除非")
_COUNT = re.compile(r"(?:分为?|共|用|按|写入?|填写|记录|登记)([一两二三四五六七八九十]|[1-9]\d?)行")
_CODE = re.compile(r"(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9][A-Za-z0-9_-]{2,39}(?![A-Za-z0-9_-])")
_ATTACHMENT = re.compile(r"^(?:附件(?:文件名|名称)?|文件名|文件名称)[\s：:]+([^/\\<>:|\s]{1,54}\.[a-zA-Z0-9]{1,8})$")
_IDENTIFIER = r"交付码|错误编号|批次编号|编号|单号|序号|代号|编码|代码"
_FIELD = re.compile(_IDENTIFIER + r"|附件文件名|附件名称|文件名")
_VALUE = re.compile(r"(" + _IDENTIFIER + r")[\s：:]+(" + _CODE.pattern + r")")
_ITEM = re.compile(QUOTE.pattern + "|" + _FIELD.pattern)
_WRITE = re.compile(r"写入|写下|写上|写(?!字板)|登记(?!表|簿)|记录(?!中|里|表|本|簿)|追加|填写|输入(?!框|法|栏)")
_END = re.compile(r"[，,。；;](?:然后|随后|接着|再|最后|并)?(?:告诉我|回答|返回|进入|切换|查找|查看|浏览|打开|"
                  r"(?:把|将).{1,64}(?:复制|移动)到)")


def readings(states):
    """只取可见的只读信息，菜单、地址、路径和待输入值不能给自己授权。"""
    yield from states.get("网页", {}).get("可见内容", ())
    for row in states.get("窗口", {}).get("控件", ()):
        if row["角色"] in ("文本", "标题", "状态", "列名"):
            yield row["名称"]


def evidence(states, trace):
    """已离开页面的只读文字可供复述，交接和结构化编号另行核验。"""
    for step in trace:
        yield from readings({step["应用"]: step["回读"]})
    yield from readings(states)


def _matches(header, lines):
    """项目、分类、版本、工单标识须在同一详情可见，不能拿交付码本身冒充工单。"""
    titles = [s.strip() for s in lines if not _ATTACHMENT.fullmatch(s.strip()) and not _VALUE.search(s)]
    text = "\n".join(titles)
    if re.search(r"正式版|已发布", header) and (
            not re.search(r"正式版|已发布", text) or re.search(r"草稿|待评审|未发布|未定稿", text)):
        return False
    ids = _CODE.findall(header)
    if ids and not set(ids).issubset(_CODE.findall(text)):
        return False
    labels = [part.strip() for s in titles for part in re.split(r"[/›>·•：:]", s) if len(part.strip()) >= 2]
    for suffix in ("项目", "分类"):
        if header.count(suffix) > 1:
            return False
        names = [label.removesuffix(suffix) for label in labels]
        if suffix in header and not any(re.search(r"(?:^|[\s的查找中下览在看库询入])" + re.escape(name) + suffix,
                                                   header) for name in names if len(name) >= 2):
            return False
    return True


def verify_window(words, state):
    """进入目标后只凭同一软件的可见文字校验项目、版本和显式编号。"""
    header = re.split(r"[，,。；;]", QUOTE.sub("", words), 1)[0]
    if not re.search("查|搜|筛选|浏览|找到|逐层|探索|进入", header):
        return
    labels = list(readings({"窗口": state}))
    if not _matches(header, labels):
        raise ValueError("当前窗口的项目或版本与指令不符")


def _sources(words, states):
    """分别审核每个窗口，避免一次授权内的多个应用拼成虚假的来源。"""
    header = re.split(r"[，,。；;]", words, 1)[0]
    for app in ("窗口", "网页"):
        lines = list(readings({app: states.get(app, {})}))
        if lines and _matches(header, lines):
            yield lines


def attachment(words, states):
    """动态附件须属于点名的项目或编号，文件夹权限仍由文件接口核实。"""
    header = re.split(r"[，,。；;]", words, 1)[0]
    if not (_CODE.search(header) or "项目" in header):
        return None
    hits = [m[1] for lines in _sources(words, states) for line in lines
            if (m := _ATTACHMENT.fullmatch(line.strip()))]
    return hits[0] if len(hits) == 1 and not PRIVATE.search(hits[0]) else None


def _report(words, states, trace):
    """只采用按要求筛选后打开、标题和错误编号同时可见的详情。"""
    filtered, found, last = False, {}, -1
    header = words.partition("写字板")[0]
    for step in trace:
        if step["应用"] != "网页":
            continue
        label = re.sub(r"^(?:页内查看|按钮)\s*", "", step.get("操作", "")).strip()
        if re.fullmatch(r"(?:failed|失败)\s*\d*", label, re.I):
            filtered = True
            continue
        lines = list(readings({"网页": step["回读"]}))
        codes = [v for key, v in _VALUE.findall("\n".join(lines)) if key == "错误编号"]
        if not codes:
            filtered = False
            continue
        if (len(codes) != 1 or not label or label not in lines or header.find(label) <= last
                or not re.search(re.escape(label) + r"(?:[，,。；;、\s]|和|再|与|随后|然后|的?详情|$)", header)
                or "筛选失败" in header and not filtered or codes[0] in found.values()):
            raise ValueError("报告的筛选、详情或访问顺序不符合要求")
        found[label] = codes[0]
        last = header.index(label)
    expected = 2 if re.search(r"[两二2]个?错误编号", header) else 1
    visible = list(readings({"网页": states.get("网页", {})}))
    if (len(found) != expected or next(reversed(found)) not in visible
            or ("错误编号", next(reversed(found.values()))) not in _VALUE.findall("\n".join(visible))):
        raise ValueError("报告详情尚未查齐或已发生变化")
    return found


def _values(field, words, states, trace, prefix=""):
    """按用户指定的字段和标签核对完整值。非报告数据须仍存在于同一详情。"""
    if field in ("附件文件名", "附件名称", "文件名"):
        found = [attachment(words, states)]
    elif field == "错误编号" and "报告" in words and "网页" in states:
        records = _report(words, states, trace)
        if not prefix:
            return list(records.values())
        found = [val for name, val in records.items() if any(
            prefix.endswith((name[:n] + "的", name[:n])) for n in range(2, len(name) + 1))]
    else:
        found = [val for lines in _sources(words, states)
                 for key, val in _VALUE.findall("\n".join(lines))
                 if key == field or field == "编号" and key.endswith(field)]
    if len(found) != 1 or not found[0] or PRIVATE.search(found[0]):
        raise ValueError("缺少同源且唯一的完整读数")
    return found


def count_lines(words):
    """只认明确总行数。每项一行、再另起一行、选择这一行均不表示总数。"""
    match = _COUNT.search(QUOTE.sub("", words))
    if match:
        n = match[1].replace("两", "二")
        return int(n) if n.isdigit() else "〇一二三四五六七八九十".index(n)
    return None


def _parts(words):
    """提取写字板部分的原文、动态字段和选区要求，查找关键字不形成写权限。"""
    masked = QUOTE.sub(lambda m: "·" * len(m[0]), words)
    if NEVER.search(masked) or re.search(r'[「」“”"]', masked):
        raise ValueError("文档授权含有限制")
    intro, marker, body = masked.partition("写字板")
    if not marker:
        body = masked
    start = len(masked) - len(body)
    body = _END.split(body, 1)[0]
    verb = _WRITE.search(body)
    if not verb:
        previous = re.search(r"(" + _FIELD.pattern + r")(?:写入|记录到|登记到)$", intro)
        if previous:
            yield "append", previous[1], False, ""
        return
    if (re.search(r"查|找|浏览|读|选中|搜|历史|现有|显示", body[:verb.start()])
            or re.search(r"查找|查看|搜索|查询|检索|是否|展示|浏览", body[verb.end():].split("·", 1)[0])):
        return
    original = words[start+verb.end():start+len(body)]
    body = body[verb.end():]
    items = list(_ITEM.finditer(original))
    if not items and re.fullmatch(r"[\w .-]{1,60}[。！!]?", original):
        yield "append", original.rstrip("。！!"), True, ""
    for item in items:
        prefix = re.split(r"[，,。；;、]", body[:item.start()])[-1]
        mode = "select" if "选中" in prefix else "append"
        literal = bool(QUOTE.fullmatch(item[0]))
        yield mode, item[0][1:-1] if literal else item[0], literal, prefix


def document_values(words):
    """仅返回用户明示写入的常量，不将查询词、动态读数或选区当成新的一行。"""
    return [v for op, v, literal, _ in _parts(words) if op == "append" and literal]


def _remaining(words, states, trace):
    """逐项比对实际正文、选区、操作顺序与原话。未查齐的读数不能授权跨应用写入。"""
    wanted = []
    for verb, name, literal, prefix in _parts(words):
        values = [name] if literal else _values(name, words, states, trace, prefix)
        wanted.extend((verb, value) for value in values)
    count = count_lines(words)
    lines = [v for op, v in wanted if op == "append"]
    if (not lines or len(set(lines)) != len(lines) or count and len(lines) != count
            or any(not v or PRIVATE.search(v) or not v.isprintable() for _, v in wanted)):
        raise ValueError("请明确每一行的内容和顺序")
    done = [(step["标识"], step["值"]) for step in trace if step["应用"] == "写字板"]
    document = states["写字板"]
    if (done != wanted[:len(done)] or document["lines"] != [v for op, v in done if op == "append"]
            or document["selected"] != (done[-1][1] if done and done[-1][0] == "select" else "")):
        raise ValueError("已有文档、选区或写入顺序发生变化")
    return wanted[len(done):]


def verify_text(words, choice, states, trace):
    """每次只批准与定稿顺序、真实读数、已完成的中间选择一致的动作。"""
    value, key = choice
    remaining = _remaining(words, states, trace)
    if (not remaining or remaining[0] != (key, value)
            or key == "select" and value not in states["写字板"]["lines"]):
        raise ValueError("文档操作超出原话或顺序不符")


def document_done(words, states, trace):
    """有未完成的正文、选区或动态引用时禁止进入下一环节。"""
    if _remaining(words, states, trace):
        raise ValueError("文档尚未完成")


def ready(words, states, trace):
    """明确要求先取得全部字段时，所有跨应用交接都要使用同一判据。"""
    if not ({"网页", "窗口"} & states.keys()) or not re.search("查|搜|筛选|读|找到|获取", words):
        return
    if not any(s["应用"] in ("网页", "窗口") for s in trace):
        raise ValueError("尚未读取来源")
    if "该附件" in words and not attachment(words, states):
        raise ValueError("未核实资料来源")
    for field in set(_FIELD.findall(QUOTE.sub("", words))):
        _values(field, words, states, trace)


def web_fields_ready(words, states, trace):
    """仅当明确要求的结构化字段在当前网页可独立核验时，才收起来源导航。"""
    if "网页" not in states or "窗口" in states or not any(s["应用"] == "网页" for s in trace):
        return False
    header = QUOTE.sub("", words)
    fields = set(_FIELD.findall(header))
    if not fields or not re.search(r"查|搜|筛选|读|找到|获取", header):
        return False
    if "该附件" in words and not attachment(words, states):
        return False
    try:
        return all(_values(field, words, states, trace) for field in fields)
    except ValueError:
        return False


def verify_answer(words, values, states, trace, *, local=None, initial=False):
    """回答须有展示过的依据。核验结构化字段时另查同帧全量数据，避免漏掉页外重复值。"""
    rows = list(evidence(states, trace))
    if any(PRIVATE.search(v) or not any(v in line for line in rows) for v in values):
        raise ValueError("回答缺少可见依据")
    intent = QUOTE.sub("", words)
    query = re.search(r"告诉我|回答|只返回", intent)
    if not values and (not trace and not initial or query):
        raise ValueError("缺少操作或查询结果")
    fields = (query and _FIELD.findall(intent[query.end():])) or _FIELD.findall(intent)
    if not query and {"写字板", "文件"} & states.keys():
        if values:
            raise ValueError("未要求额外复述内容")
    elif fields:
        expected = [v for field in fields for v in _values(field, words, local or states, trace)]
        if values != list(dict.fromkeys(expected)):
            raise ValueError("读数或回答顺序不符")
