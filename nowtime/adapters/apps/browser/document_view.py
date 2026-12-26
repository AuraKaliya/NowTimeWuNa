"""协作网页只读投影。仅保留可见文字和候选菜单，DOM 身份、地址与几何只在浏览器线程验证。"""

from collections import Counter
from dataclasses import dataclass
import re
from unicodedata import normalize
from urllib.parse import unquote

from nowtime.adapters.windows import controls as uia, foreground as d


CHANGED = "协作网页、页面内容或可用控件已改变，请核对后重新发令。"
_SEARCH = re.compile(r"搜[索寻]|检索|查询|查找|筛选|关键词|关键字|\b(?:search|query|find|filter)\b", re.I)
_REQUEST = re.compile(r"查|搜|检索|筛选|找到|打开|读取|浏览|查看|探索|点击|切换|展开|看看|\b(?:search|find|view|browse|open|filter)\b", re.I)
_EXPLAIN = re.compile(r"教我|如何|怎么|能否|不要|禁止|不许|别动|请勿|无需|不需要|仅讲解|只讲解|不操作|不点击")
_BROWSE = re.compile(
    r"查看|浏览|详情|明细|记录|中心|分类|目录|列表|清单|附件|版本|正式版|档案|报告|"
    r"更多|展开|收起|返回|首页|上一页|下一页|概览|分组|历史|最近|帮助|(?:^|\s)v\d+\."
    r"|\b(?:view|details?|more|next|previous|back|home|category|history|browse|expand|collapse|help)\b",
    re.I,
)
_DANGER = re.compile(
    r"支付|充值|扣款|退款|签署|保存|下载|导出|导入|注册|启用|安装|转移|开通|添加|新增|撤销|"
    r"重启|更新|编辑|修改|取消|移交|邀请|复制|拷贝|粘贴|绑定|解除|同意|拒绝|申请|拨打|创建|"
    r"\b(?:create|save|download|import|export|register|enable|install|subscribe|edit|update|paste|copy|"
    r"add|cancel|invite|archive|restore|checkout|order|approve|deny|request|apply|connect|disconnect)\b",
    re.I,
)
_PRIVATE = re.compile(r"(?:\w+://|[A-Za-z]:[\\/]|\\\\|\S+@\S+\.\S+|\d{11,}|[\w.-]{32,})", re.ASCII)
_HASH = re.compile(r"#[\w?&=.%+:-]{1,256}", re.ASCII)

# 不从可编辑区域、不可见文本或页面标题中取值。空框仅提供标签，不读取原值。
# 同一文档内节点重建后 WeakMap 会分配新序号，同名同位置也不能续用原操作。
IDENTITY = """() => {
    const nodes=new WeakMap(); let serial=0;
    return {doc:document, id:el=>{if(!nodes.has(el)) nodes.set(el, ++serial); return nodes.get(el)}};
}"""
READ = r"""owner => {
    if (document !== owner.doc || !document.body ||
        document.querySelector('iframe,frame,object,embed,input[type=password],input[type=file],[contenteditable]')) return null;
    const tidy=s=>(s||'').replace(/\s+/g,' ').trim();
    function visible(el,r) {
        if (!r.width || !r.height || !el.checkVisibility({opacityProperty:true,visibilityProperty:true}) ||
            el.closest('[inert],[hidden],[aria-hidden=true]')) return false;
        const hit=document.elementFromPoint(r.x+r.width/2, r.y+r.height/2);
        return hit && el.contains(hit);
    }
    const text=[], nodes=[];
    const walk=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
    for (let t=walk.nextNode(), n=0; t; t=walk.nextNode()) {
        if (++n>5000 || text.length>96) return null;
        const el=t.parentElement, s=tidy(t.nodeValue);
        if (!s || s===document.title || !el || el.closest('script,style,noscript,form,textarea,select,button,a,svg,template')) continue;
        const range=document.createRange();
        range.selectNodeContents(t);
        const lines=Array.from(range.getClientRects());
        if (!lines.length || lines.some(r=>r.top<0 || r.bottom>innerHeight || r.left<0 ||
            r.right>innerWidth || !visible(el,r))) continue;
        text.push(s);
    }
    for (const el of document.querySelectorAll('a[href],button,input')) {
        const r=el.getBoundingClientRect();
        if (!visible(el,r) || r.left<0 || r.top<0 || r.bottom>innerHeight || r.right>innerWidth ||
            el.matches(':disabled,[download],[formaction],[form],[popovertarget],[commandfor],[data-href]') ||
            el.closest('form,[aria-disabled=true]') || el.form) continue;
        let role, label=tidy(el.innerText), href='';
        if (el.localName==='a') {
            href=el.getAttribute('href');
            if (!href.startsWith('#') || el.target || el.hasAttribute('ping') ||
                el.href.split('#')[0]!==location.href.split('#')[0] || el.hash===location.hash) continue;
            role='fragment';
        } else {
            if (el.closest('[href]') || el.hasAttribute('onclick') || el.hasAttribute('oninput') ||
                el.hasAttribute('onchange')) continue;
            if (el.localName==='button') {
                if (el.hasAttribute('type') && el.type!=='button') continue;
                role='visit';
            } else {
                if (!['text','search'].includes(el.type) || el.readOnly || el.value ||
                    !['','off'].includes(el.autocomplete) || el.list) continue;
                role='search';
                label=tidy(Array.from(el.labels||[], l=>l.innerText).join(' ')) || tidy(el.placeholder);
            }
        }
        const aria=tidy(el.getAttribute('aria-label'));
        if (!label || label.length>64 || (aria && aria!==label)) continue;
        nodes.push([role,label,href,owner.id(el),[r.x,r.y,r.width,r.height]]);
        if (nodes.length>96) return null;
    }
    return [text,nodes];
}"""
ELEMENT = """(owner, id) => document===owner.doc &&
    Array.from(document.querySelectorAll('a[href],button,input')).find(el=>owner.id(el)===id)"""


@dataclass(frozen=True)
class Item:
    """候选动作在页面中的局部身份。片段只用于原文档的只读定位，不能作为 URL 交给模型。"""

    kind: str
    name: str
    fragment: str
    serial: int
    box: tuple

    @property
    def label(self):
        """模型只看到可见标签和允许的操作种类。"""
        if self.kind == "search":
            return f"填写查询框 {self.name}（value）"
        return ("按钮 " if self.kind == "visit" else "页内查看 ") + self.name


def sensitive(text):
    """阻止凭据、绝对路径及常见私密标识出现在菜单和摘要里。"""
    normalized = normalize("NFKC", text)
    return (not normalized.isprintable() or d._SECRET.search(normalized) or _PRIVATE.search(normalized))


def _allowed(item, words, offline, search):
    """点击只开放命名明确的低风险页内导航。离线片段浏览不点击或提交链接。"""
    name = normalize("NFKC", item.name)
    if uia.HIGH_IMPACT.search(name) or _DANGER.search(name):
        return False
    # 相邻记录的箭头不带对象身份。按名称查阅时应返回列表逐条核实再打开。
    adjacent = re.fullmatch(r"[«‹<>»›←→\s]*(prev(?:ious)?|next|[上下]一[条项个])[«‹<>»›←→\s]*", name, re.I)
    if adjacent and item.kind in ("fragment", "visit"):
        forward = adjacent[1].lower().startswith(("n", "下"))
        direction = r"下一[项条个页]|\bnext\b" if forward else r"上一[项条个页]|\bprev(?:ious)?\b"
        if not re.search(direction, words, re.I):
            return False
    if item.kind == "fragment":
        ref = unquote(item.fragment)
        if (not _HASH.fullmatch(item.fragment) or sensitive(ref) or d._RISK.search(ref)
                or _DANGER.search(ref) or any(c in ref for c in "/\\;@<>")):
            return False
        # 离线报告中的记录标题可能包含业务动词，仅允许用户点名查看的原文档片段。
        if d._RISK.search(name):
            return (offline is True and not d._RISK.match(name) and item.name in words
                    and bool(re.search(r"查|看|详情|报告|读取", words)))
        return True
    if item.fragment or d._RISK.search(name):
        return False
    if item.kind == "search":
        return bool(_SEARCH.search(name) or search)
    return item.kind == "visit" and bool(_BROWSE.search(name) or _SEARCH.search(name) or item.name in words)


@dataclass(frozen=True)
class View:
    """任何可见读数或候选身份变化都会使旧菜单失效。"""

    lines: tuple[str, ...]
    items: tuple[Item, ...]

    @classmethod
    def project(cls, raw, words, offline):
        """仅从当前可见视图生成候选。同名或受限控件不进入菜单。"""
        if not raw:
            raise d.DesktopError("无法安全读取该网页。请使用不含嵌入页或敏感内容的普通页面。")
        lines, nodes = raw
        items = [Item(kind, name, ref, uid, tuple(box)) for kind, name, ref, uid, box in nodes]
        if (sum(map(len, lines)) > 3200 or len(lines) > 96 or len(items) > 96
                or any(sensitive(s) for s in (*lines, *(item.name for item in items)))
                or d._SECRET.search(normalize("NFKC", "".join(lines)))
                or len({item.serial for item in items}) != len(items)):
            raise d.DesktopError("网页文字过多或包含敏感信息，已停止转发。")
        counts = Counter((i.kind, i.name) for i in items)
        search = any(_SEARCH.search(line) for line in lines)
        allowed = ()
        if _REQUEST.search(words) and not _EXPLAIN.search(words):
            allowed = tuple(i for i in items if counts[i.kind, i.name] == 1 and _allowed(i, words, offline, search))
        if len(allowed) > 32 or not (lines or allowed):
            raise d.DesktopError(CHANGED)
        return cls(tuple(lines), allowed)
