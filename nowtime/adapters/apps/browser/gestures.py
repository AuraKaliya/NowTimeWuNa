"""独立页面的定向滚动和滑块手势。仅在所属浏览器工作线程调用。"""

from nowtime.adapters.windows import foreground as d
from nowtime.core.observation import inside


# 跨两次检查只保存网页对象，不把命中元素、文本或脚本返回给调用方。
_SCROLLER = r"""({x,y,horizontal,amount}) => {
 const prop=horizontal?'scrollLeft':'scrollTop';
 function locate(){
   const hit=document.elementFromPoint(x,y);
   if(!hit || document.querySelector('input[type=password]') ||
       hit.closest('iframe,frame,embed,object,input,textarea,select,button,form,[href],[contenteditable],[inert],[aria-hidden=true]'))
       return null;
   for(let node=hit;node;node=node.parentElement){
     const style=getComputedStyle(node), overflow=horizontal?style.overflowX:style.overflowY;
     if(style.visibility!=='visible'||Number(style.opacity)===0) return null;
     if(node!==document.scrollingElement && !['auto','scroll','overlay'].includes(overflow)) continue;
     if(['hidden','clip'].includes(overflow)) return null;
     const limit=horizontal?node.scrollWidth-node.clientWidth:node.scrollHeight-node.clientHeight;
     if(limit<=0) continue;
     const left=horizontal&&style.direction==='rtl'?-limit:0;
     // 到达内层边界时不滚动它的父级。
     if(amount>0?node[prop]>=left+limit:node[prop]<=left) return null;
     return node;
   }
   return null;
 }
 const el=locate(), pos=el?.[prop];
 if(!el) return null;
 return ()=>{
   if(!el.isConnected || el!==locate() || el[prop]!==pos) return false;
   el.scrollBy({top:horizontal?0:amount,left:horizontal?amount:0,behavior:'instant'});
   return el.isConnected&&(el[prop]-pos)*amount>0;
 };
}"""

_SLIDER = r"""(el,p)=>{
 const r=el.getBoundingClientRect(), style=getComputedStyle(el);
 if(!el.isConnected || el.type!=='range'||el.matches(':disabled')||el.readOnly||el.form||
     el.closest('a,area,form,[href],[formaction],[inert],[contenteditable],[aria-disabled=true],[aria-hidden=true]')||
     document.querySelector('input[type=password]')||style.visibility!=='visible'||Number(style.opacity)===0||
     style.direction!=='ltr'||style.writingMode!=='horizontal-tb'||style.transform!=='none'||
     r.width<80 || r.width<3*r.height ||
     [r.x,r.y,r.width,r.height].some((v,i)=>Math.abs(v-p.local[i])>1) ||
     !p.path.every(([x,y])=>document.elementFromPoint(x,y)===el)) return false;
 const lo=el.min===''?0:Number(el.min), hi=el.max===''?100:Number(el.max);
 if(!Number.isFinite(lo)||!Number.isFinite(hi)||hi<=lo) return false;
 const track=r.width-r.height, from=p.path[0][0], to=p.path.at(-1)[0];
 const centre=n=>r.x+r.height/2+track*(n-lo)/(hi-lo);
 if(p.phase==='start') return el.valueAsNumber===p.previous &&
     Math.abs(centre(p.previous)-from)<=Math.min(8,r.height/2);
 if(p.phase==='end') return (el.valueAsNumber-p.previous)*(to-from)>0 &&
     Math.abs(centre(el.valueAsNumber)-to)<=Math.min(10,r.height/2);
 return true;
}"""


def _point(snapshot, action, dpr, prefix=""):
    """按渲染区物理原点和网页缩放率映射到顶层页面，不触碰浏览器工具栏。"""
    pos = d._point(snapshot, action, prefix)
    if not inside(pos, snapshot.viewport_rect):
        raise d.DesktopError("目标不在当前网页内。")
    return tuple((v - origin) / dpr for v, origin in zip(pos, snapshot.viewport_rect))


def _commit(stop, before_apply):
    """页面线程距每次写入最近的位置再次检查停止、会话和焦点。"""
    d._checkpoint(stop)
    if before_apply:
        before_apply()
    d._checkpoint(stop)


def scroll(page, snapshot, action, dpr, stop, before_apply):
    """在命中点绑定可滚动的最近容器，只接受实际偏移发生同向变化。"""
    x, y = _point(snapshot, action, dpr)
    horizontal = action["type"] == "hscroll"
    amount = action["steps"] * (96 if horizontal else -96)
    target = page.evaluate_handle(_SCROLLER, dict(x=x, y=y, horizontal=horizontal, amount=amount))
    try:
        if not target.evaluate("fn=>typeof fn==='function'"):
            raise d.DesktopError("这里已到滚动边界或没有可用的网页滚动区。")
        _commit(stop, before_apply)
        if target.evaluate("fn=>fn()") is not True:
            raise d.DesktopError("网页没有表现出预期的滚动，请重新观察。")
        return True
    finally:
        target.dispose()


def drag(page, el, snapshot, params, action, dpr, stop, before_apply):
    """仅拖动顶层页面中可复核的水平滑块。每段检查，取消或异常后仍释放页面按键。"""
    start, end = _point(snapshot, action, dpr), _point(snapshot, action, dpr, "to_")
    if abs(end[0] - start[0]) < 10:
        raise d.DesktopError("网页滑块的拖动距离过短。")
    path = [tuple(round(v + (w - v) * i / 12) for v, w in zip(start, end)) for i in range(13)]
    progress = getattr(stop, "progress", None)

    def check(phase):
        """指针轨迹须持续被原控件独占，滑块必须接受了相应位移。"""
        d._checkpoint(stop)
        if el.evaluate(_SLIDER, dict(params, path=path, phase=phase)) is not True:
            raise d.DesktopError("无法核实网页滑块的位置或拖动结果，请检查原控件。")

    check("start")
    _commit(stop, before_apply)
    page.mouse.move(*path[0])
    check("start")
    _commit(stop, before_apply)
    fraction = 0.0
    try:
        page.mouse.down()
        if progress:
            progress(0, True)
        for index, point in enumerate(path[1:], 1):
            check("moving")
            _commit(stop, before_apply)
            page.mouse.move(*point)
            fraction = index / (len(path) - 1)
            if progress:
                progress(fraction, True)
    finally:
        page.mouse.up()
        if progress:
            progress(fraction, False)
    check("end")
    return True
