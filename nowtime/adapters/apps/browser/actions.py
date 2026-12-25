"""Fixed DOM actions for the one page owned by the collaboration browser.

Only the browser worker calls Playwright. It must keep navigation, new pages and
downloads guarded for the lifetime of the binding, including page event handlers.
"""

from __future__ import annotations

from contextlib import ExitStack

from nowtime.adapters.windows import foreground as d

_ROLES = {50000: "button", 50002: "checkbox", 50004: "textbox"}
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
     [el.onclick,el.oninput,el.onchange].map(f=>String(f||'')).join(' '))) return false;
 if(p.role==='checkbox'){
   if(el.localName!=='input'||el.type!=='checkbox'||el.indeterminate||el.checked!==p.checked) return false;
 } else if (p.role==='button'){
   if(el.localName!=='button'||el.type==='reset'||el.getAttribute('type')?.toLowerCase()==='submit'||el.hasAttribute('popovertarget') ||
       el.hasAttribute('commandfor')) return false;
 } else if (p.role==='textbox') {
   if(el.localName!=='input'||el.type!=='text'||el.readOnly||el.value!=='' ||
      !['','off'].includes(el.autocomplete) || (el.maxLength>=0&&el.maxLength<p.text.length)) return false;
   if(p.apply){
     Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(el,p.text);
     el.dispatchEvent(new Event('input',{bubbles:true}));
     el.dispatchEvent(new Event('change',{bubbles:true}));
   }
   return true;
 } else return false;
 if(p.apply) HTMLElement.prototype.click.call(el);
 return true;
}"""
_LOCAL = "el => {const r=el.getBoundingClientRect();return [r.x,r.y,r.width,r.height]}"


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


def _mapped(snapshot, box, viewport):
    width, height, dpr = viewport
    if min(width, height, dpr) <= 0:
        raise d.DesktopError(_CHANGED)
    x, y, right, bottom = snapshot.viewport_rect
    if abs(right - x - width * dpr) > 5 or abs(bottom - y - height * dpr) > 5:
        raise d.DesktopError(_CHANGED)
    x1, y1 = x + box["x"] * dpr, y + box["y"] * dpr
    return x1, y1, x1 + box["width"] * dpr, y1 + box["height"] * dpr


def _contains(box, point):
    return box[0] <= point[0] < box[2] and box[1] <= point[1] < box[3]


def invoke(page, snapshot, control, action, stop=None, *, before_apply=None):
    """Accept a verified UIA ID and rebind exactly one visible DOM control, or fail."""
    from nowtime.adapters.windows.controls import HIGH_IMPACT

    d._checkpoint(stop)
    d.describe(snapshot, action)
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
        or action["type"] not in ("hover", "type" if role == "textbox" else "click")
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
                "role": role,
                "name": control.name,
                "checked": control.checked,
                "text": action.get("text", ""),
                "local": local,
                "apply": False,
            }
            if not el.evaluate(_APPLY, params):
                raise d.DesktopError(_DENIED)
            box = el.bounding_box()
            if not box or any(
                abs(a - b) > 5
                for a, b in zip(_mapped(snapshot, box, page.evaluate(_SIZE)), control.box, strict=True)
            ):
                raise d.DesktopError(_CHANGED)
            _verify_frames(frame, box, stop)
            if before_apply:
                before_apply()
            d._checkpoint(stop)
            if action["type"] == "hover":
                # 只移动协作页面的指针，避免为定位滚动或激活窗口。
                if not el.evaluate(_APPLY, params):
                    raise d.DesktopError(_CHANGED)
                page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                if not el.evaluate("e => e.isConnected && e.matches(':hover')"):
                    raise d.DesktopError("未能确认网页悬停状态。")
                return
            if not el.evaluate(_APPLY, dict(params, apply=True)):
                raise d.DesktopError(_CHANGED)
    except d.DesktopError:
        raise
    except Exception as exc:
        raise d.DesktopError(_CHANGED) from exc
