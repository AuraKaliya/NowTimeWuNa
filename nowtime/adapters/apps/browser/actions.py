"""Fixed DOM actions for the one page owned by the collaboration browser.

Only the browser worker calls Playwright. It must keep navigation, new pages and
downloads guarded for the lifetime of the binding, including page event handlers.
"""

from __future__ import annotations

from contextlib import ExitStack

from nowtime.adapters.apps.browser import gestures
from nowtime.adapters.windows import foreground as d
from nowtime.core.operations import DIRECTED_KEYS

_ROLES = {50000: "button", 50002: "checkbox", 50004: "textbox", 50015: "slider"}
_ALLOWED = {"button": ("click", "hover"), "checkbox": ("click", "set_checked", "hover"),
            "textbox": ("type", "key", "hover"), "slider": ("set_range", "drag")}
_CHANGED = "网页内容、控件状态或位置已变化，请重新观察。"
_DENIED = "此网页控件无法安全地后台操作，请手动完成。"
_SIZE = "() => [innerWidth,innerHeight,devicePixelRatio]"
# Only values cross the JS boundary. No caller-supplied selectors or code.
_APPLY = r"""(el, p) => {
 const tidy = s => (s || '').replace(/\s+/g, ' ').trim();
 const name = tidy(el.getAttribute('aria-label')) ||
   tidy((el.getAttribute('aria-labelledby')||'').split(/\s+/).map(
      id => document.getElementById(id)?.innerText || '').join(' ')) ||
   tidy(Array.from(el.labels || [], label=>label.innerText).join(' ')) ||
   tidy(el.innerText) || tidy(el.title);
 if (!el.isConnected || !el.matches('input,button') || el.matches(':disabled') ||
     el.closest('a,area,form,[href],[formaction],[inert],[contenteditable],[aria-disabled=true],[aria-hidden=true]') ||
     el.form || el.hasAttribute('form') || name!==p.name ||
     document.querySelector('input[type=password]') || el.hasAttribute('download') || el.hasAttribute('data-href')) return false;
 const r=el.getBoundingClientRect(), x=r.x+r.width/2, y=r.y+r.height/2;
 if (!r.width || !r.height || !el.contains(document.elementFromPoint(x,y)) ||
     getComputedStyle(el).visibility!=='visible' || Number(getComputedStyle(el).opacity)===0 ||
     [r.x,r.y,r.width,r.height].some((v,i)=>Math.abs(v-p.local[i])>1)) return false;
 if (/\b(location|open|close|submit|requestSubmit|navigate|download|focus|fetch|history|showPicker|sendBeacon|XMLHttpRequest)\b/i.test(
     [el.onclick,el.oninput,el.onchange,el.onselect,el.onpointerdown,el.onpointerup,el.onmousedown,el.onmouseup]
         .map(f=>String(f||'')).join(' '))) return false;
 if(p.role==='checkbox'){
   if(el.localName!=='input'||el.type!=='checkbox'||el.indeterminate||el.checked!==p.checked) return false;
   if(p.type==='set_checked' && typeof p.wanted!=='boolean') return false;
   if(p.type==='set_checked' && p.wanted===p.checked) return true;
 } else if (p.role==='slider') {
   if(el.localName!=='input'||el.type!=='range'||el.readOnly||
      !Number.isFinite(p.previous)||el.valueAsNumber!==p.previous) return false;
   if(p.type==='drag') return true;
   if(p.type!=='set_range'||!Number.isFinite(p.wanted)) return false;
   const preview=el.cloneNode(false);
   preview.valueAsNumber=p.wanted;
   if(preview.valueAsNumber!==p.wanted || !preview.validity.valid) return false;
   if(!p.apply || p.wanted===p.previous) return true;
   Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'valueAsNumber').set.call(el,p.wanted);
   el.dispatchEvent(new Event('input',{bubbles:true}));
   el.dispatchEvent(new Event('change',{bubbles:true}));
   return el.isConnected && el.valueAsNumber===p.wanted;
 } else if (p.role==='button'){
   if(el.localName!=='button'||el.type==='reset'||el.getAttribute('type')?.toLowerCase()==='submit'||el.hasAttribute('popovertarget') ||
       el.hasAttribute('commandfor')) return false;
 } else if (p.role==='textbox') {
   if(el.localName!=='input'||el.type!=='text'||el.readOnly||!['','off'].includes(el.autocomplete)) return false;
   if(p.type==='key'){
     // 只改目标框内的选区。原文留在页面，禁止聚焦、剪贴板和键盘事件。
     const value=el.value, n=value.length, a=el.selectionStart, b=el.selectionEnd;
     if(n>32768 || !Number.isInteger(a) || !Number.isInteger(b)) return false;
     const shift=p.key.startsWith('shift+'), back=el.selectionDirection==='backward';
     const cursor=back?a:b, anchor=back?b:a;
     let start,end,dir='forward',next;
     if(p.key==='ctrl+a'){start=0;end=n;}
     else {
       const key=p.key.split('+').at(-1), word=p.key.startsWith('ctrl+');
       if(key==='home') next=0;
       else if(key==='end') next=n;
       else if(key==='left'||key==='right'){
         if(!shift&&!word&&a!==b) next=key==='left'?a:b;
         else {
           const segments=new Intl.Segmenter(undefined,{granularity:word?'word':'grapheme'}).segment(value);
           next=key==='left'?0:n;
           for(const item of segments){
             if(word&&!item.isWordLike) continue;
             if(key==='right'&&item.index>cursor){next=item.index;break;}
             if(key==='left'&&item.index<cursor) next=item.index;
           }
         }
       } else return false;
       start=shift?Math.min(anchor,next):next;
       end=shift?Math.max(anchor,next):next;
       if(shift&&next<anchor) dir='backward';
     }
     if(!p.apply) return true;
     HTMLInputElement.prototype.setSelectionRange.call(el,start,end,dir);
     return el.isConnected&&el.value===value&&el.selectionStart===start&&el.selectionEnd===end;
   }
   if(el.value!=='' || (el.maxLength>=0&&el.maxLength<p.text.length)) return false;
   if(p.apply){
     Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(el,p.text);
     el.dispatchEvent(new Event('input',{bubbles:true}));
     el.dispatchEvent(new Event('change',{bubbles:true}));
   }
   return !p.apply || (el.isConnected&&el.value===p.text);
 } else return false;
 if(p.apply) HTMLElement.prototype.click.call(el);
 return !p.apply || p.role==='button' || (el.isConnected&&!el.indeterminate&&el.checked===!p.checked);
}"""
_LOCAL = "el => {const r=el.getBoundingClientRect();return [r.x,r.y,r.width,r.height]}"

# 表单组件可能在 input/change 的异步处理中恢复旧值。核实原节点，不能按名称再找一个。
_READBACK = """(el,p)=>{
 if(!el.isConnected||el.localName!=='input'||el.form||el.matches(':disabled')||
    document.querySelector('input[type=password]')) return false;
 if(p.role==='checkbox') return el.type==='checkbox'&&!el.indeterminate&&el.checked===!p.checked;
 if(p.role==='slider') return el.type==='range'&&el.valueAsNumber===p.wanted;
 return p.role==='textbox'&&el.type==='text'&&el.value===p.text;
}"""


_FRAME = r"""(el, [x,y]) => {
 const r=el.getBoundingClientRect();
 return el.isConnected && el.localName==='iframe' && x>=0 && y>=0 &&
    x<r.width && y<r.height && getComputedStyle(el).visibility==='visible' &&
    Number(getComputedStyle(el).opacity)>0 &&
    document.elementFromPoint(r.x+x,r.y+y)===el &&
    !document.querySelector('input[type=password]');
}"""


def _verify_frames(frame, box, stop):
    """An inner document cannot see sibling overlays covering its iframe."""
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    for _ in range(32):
        if not frame.parent_frame:
            return
        d._checkpoint(stop)
        host = frame.frame_element()
        try:
            rect = host.bounding_box()
            if not rect or not host.evaluate(_FRAME, [cx - rect["x"], cy - rect["y"]]):
                raise d.DesktopError(_DENIED)
        finally:
            host.dispose()
        frame = frame.parent_frame
    raise d.DesktopError(_DENIED)


def _scale(snapshot, viewport):
    """校验原生渲染区与页面视口尺寸，拒绝切换显示器过程中未同步的页面。"""
    width, height, dpr = viewport
    if min(width, height, dpr) <= 0:
        raise d.DesktopError(_CHANGED)
    x, y, right, bottom = snapshot.viewport_rect
    if abs(right - x - width * dpr) > 5 or abs(bottom - y - height * dpr) > 5:
        raise d.DesktopError(_CHANGED)
    return dpr


def _mapped(snapshot, box, dpr):
    """用已核对的缩放率映射控件外框。"""
    x, y = snapshot.viewport_rect[:2]
    x1, y1 = x + box["x"] * dpr, y + box["y"] * dpr
    return x1, y1, x1 + box["width"] * dpr, y1 + box["height"] * dpr


def _contains(box, point):
    return box[0] <= point[0] < box[2] and box[1] <= point[1] < box[3]


def invoke(page, snapshot, control, action, stop=None, *, before_apply=None):
    """将网页控件绑定到唯一可见 DOM 节点，定位错误不重试，按钮点击仍需另行核对目标。"""
    from nowtime.adapters.windows.controls import HIGH_IMPACT

    d._checkpoint(stop)
    d.describe(snapshot, action)
    kind = action["type"]
    if kind in ("scroll", "hscroll") and control is None and "id" not in action:
        dpr = _scale(snapshot, page.evaluate(_SIZE))
        return gestures.scroll(page, snapshot, action, dpr, stop, before_apply)
    if not control:
        raise d.DesktopError(_DENIED)
    role = _ROLES.get(control.role)
    if (
        not role
        or control not in snapshot.controls
        or not control.name
        or not control.runtime_id
        or not control.enabled
        or control.blocked
        or d._RISK.search(control.name)
        or d._SECRET.search(control.name)
        or HIGH_IMPACT.search(control.name)
        or kind not in _ALLOWED[role]
        or (kind == "key" and ("id" not in action or action["key"] not in DIRECTED_KEYS))
        or ("id" in action and d._control(snapshot, action) != control)
        or ("id" not in action and not _contains(control.box, d._point(snapshot, action)))
        or (role == "checkbox" and type(control.checked) is not bool)
    ):
        raise d.DesktopError(_DENIED)
    try:
        with ExitStack() as stack:
            found = []
            for frame in page.frames:
                d._checkpoint(stop)
                locator = frame.get_by_role(role, name=control.name, exact=True)
                for el in locator.element_handles():
                    stack.callback(el.dispose)
                    if el.is_visible():
                        found.append((frame, el))
            if len(found) != 1:
                raise d.DesktopError("未找到唯一可见的同名网页控件。")
            frame, el = found[0]
            if not el.is_enabled():
                raise d.DesktopError(_DENIED)
            local = el.evaluate(_LOCAL)
            params = {
                "type": kind,
                "role": role,
                "name": control.name,
                "checked": control.checked,
                "previous": control.range_value,
                "wanted": action.get("checked", action.get("value")),
                "key": action.get("key"),
                "text": action.get("text", ""),
                "local": local,
                "apply": False,
            }
            if el.evaluate(_APPLY, params) is not True:
                raise d.DesktopError(_DENIED)
            box = el.bounding_box()
            dpr = _scale(snapshot, page.evaluate(_SIZE))
            if not box or any(
                abs(a - b) > 5
                for a, b in zip(_mapped(snapshot, box, dpr), control.box, strict=True)
            ):
                raise d.DesktopError(_CHANGED)
            _verify_frames(frame, box, stop)
            d._checkpoint(stop)
            if kind == "drag":
                if frame.parent_frame:
                    raise d.DesktopError("只支持顶层网页滑块的拖动。")
                return gestures.drag(page, el, snapshot, params, action, dpr, stop, before_apply)
            # 读回即已满足的目标无需占用输入许可，更不能翻转一次。
            if ((kind == "set_checked" and action["checked"] is control.checked)
                    or (kind == "set_range" and action["value"] == control.range_value)):
                if el.evaluate(_APPLY, params) is not True:
                    raise d.DesktopError(_CHANGED)
                return True
            if action["type"] == "hover":
                # 只移动协作页面的指针，避免为定位滚动或激活窗口。
                if el.evaluate(_APPLY, params) is not True:
                    raise d.DesktopError(_CHANGED)
                if before_apply:
                    before_apply()
                d._checkpoint(stop)
                page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                if el.evaluate("e => e.isConnected && e.matches(':hover')") is not True:
                    raise d.DesktopError("未能确认网页悬停状态。")
                return True
            if before_apply:
                before_apply()
            d._checkpoint(stop)
            if el.evaluate(_APPLY, dict(params, apply=True)) is not True:
                raise d.DesktopError("无法核实网页控件的操作结果，请检查当前状态。")
            if kind in ("set_checked", "type", "set_range") or role == "checkbox":
                page.wait_for_timeout(45)
                d._checkpoint(stop)
                if el.evaluate(_READBACK, params) is not True:
                    raise d.DesktopError("网页修改后没有保留目标值，请检查原控件。")
            return role != "button"
    except d.DesktopError:
        raise
    except Exception as exc:
        raise d.DesktopError(_CHANGED) from exc
