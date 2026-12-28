"""Offline tests for the independent browser worker. No browser, user tab or model."""


from __future__ import annotations

import shutil
import subprocess
import unittest
from dataclasses import replace
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock

from nowtime.adapters.windows import foreground as d
from nowtime.adapters.apps.browser import actions as web
from nowtime.adapters.apps.browser import gestures


class WebActions(unittest.TestCase):
    def setUp(self):
        self.node = d.Control(
            50002, "复选框", "显示网格", (-300, 150, -275, 175), (1, 2), True, False, False
        )
        # 与独立浏览器线程一样，从已授权的窗口快照构造渲染区映射。
        rect = (-400, 100, 600, 725)
        snapshot = d.Snapshot(15, "测试页", 31, rect, (self.node,), None, monotonic())
        self.snap = SimpleNamespace(**vars(snapshot), viewport_rect=rect)
        self.action = {"type": "click", "id": 1}
        self.stop = Event()
        self.el = Mock()
        self.el.is_visible.return_value = True
        self.el.is_enabled.return_value = True
        self.el.bounding_box.return_value = {"x": 80, "y": 40, "width": 20, "height": 20}
        self.el.evaluate.side_effect = [[10, 20, 20, 20], True, True, True]
        self.page = Mock()
        self.page.frames = [Mock(parent_frame=None), Mock()]
        self.page.frames[1].parent_frame = self.page.frames[0]
        self.host = self.page.frames[1].frame_element.return_value
        self.host.bounding_box.return_value = {"x": 5, "y": 15}
        self.host.evaluate.return_value = True
        self.page.frames[0].get_by_role.return_value.element_handles.return_value = []
        self.page.frames[1].get_by_role.return_value.element_handles.return_value = [self.el]
        self.page.evaluate.return_value = [800, 500, 1.25]

    def invoke(self):
        web.invoke(self.page, self.snap, self.node, self.action, self.stop)

    def test_recheck_aborts_after_validation_before_script_can_apply(self):
        def takeover():
            raise d.DesktopError("用户已切回网页")

        with self.assertRaisesRegex(d.DesktopError, "切回"):
            web.invoke(self.page, self.snap, self.node, self.action, self.stop, before_apply=takeover)
        self.assertFalse(self.el.evaluate.call_args.args[1]["apply"])
        self.el.dispose.assert_called_once()

    def test_iframe_control_uses_pinned_handle_at_125_percent(self):
        self.invoke()
        self.page.frames[1].get_by_role.assert_called_once_with("checkbox", name="显示网格", exact=True)
        self.assertTrue(self.el.evaluate.call_args_list[-2].args[1]["apply"])
        self.assertEqual(self.el.evaluate.call_args.args[0], web._READBACK)
        self.el.dispose.assert_called_once()
        self.el.click.assert_not_called()

    def test_occluded_frame_refused_before_invocation(self):
        self.host.evaluate.return_value = False
        with self.assertRaises(d.DesktopError):
            self.invoke()
        self.assertFalse(self.el.evaluate.call_args.args[1]["apply"])
        self.host.dispose.assert_called_once()

    def test_duplicate_across_frames_refused(self):
        self.page.frames[0].get_by_role.return_value.element_handles.return_value = [Mock()]
        with self.assertRaises(d.DesktopError):
            self.invoke()
        self.el.evaluate.assert_not_called()

    def test_moved_after_observation_refused(self):
        self.el.bounding_box.return_value["x"] += 100
        with self.assertRaises(d.DesktopError):
            self.invoke()
        self.assertFalse(self.el.evaluate.call_args.args[1]["apply"])

    def test_cancel_while_checking_viewport(self):
        self.page.evaluate.side_effect = lambda *_: self.stop.set() or [800, 500, 1.25]
        with self.assertRaises(d.DesktopError):
            self.invoke()
        self.assertFalse(self.el.evaluate.call_args.args[1]["apply"])

    def test_unbound_and_risky_controls_never_dispatch(self):
        for node in (
            replace(self.node, role=50005),
            replace(self.node, name="发送"),
            replace(self.node, checked=None),
            replace(self.node, runtime_id=()),
        ):
            self.snap.controls = (node,)
            with self.assertRaises(d.DesktopError):
                web.invoke(self.page, self.snap, node, self.action, self.stop)
        self.el.evaluate.assert_not_called()

    def test_input_is_a_parameter_not_a_selector_or_script(self):
        self.node = replace(self.node, role=50004, kind="编辑", checked=None, name="项目名称")
        self.snap.controls = (self.node,)
        self.action = {"type": "type", "id": 1, "text": "春日计划"}
        self.invoke()
        script, p = self.el.evaluate.call_args_list[-2].args
        self.assertEqual(script, web._APPLY)
        self.assertNotIn("春日计划", script)
        self.assertEqual(p["text"], "春日计划")
        self.el.fill.assert_not_called()

    def test_delayed_checkbox_rollback_does_not_report_success(self):
        """点击后被页面异步还原时，不能报告成功也不能补发点击。"""
        self.el.evaluate.side_effect = [[10, 20, 20, 20], True, True, False]
        with self.assertRaisesRegex(d.DesktopError, "保留目标值"):
            self.invoke()
        writes = [call for call in self.el.evaluate.call_args_list
                  if call.args[0] == web._APPLY and call.args[1]["apply"]]
        self.assertEqual(len(writes), 1)

    def test_idempotent_checkbox_and_slider_do_not_commit(self):
        """现场已经满足时只核对，不提交也不触发事件。"""
        commit = Mock()
        for node, action in ((self.node, dict(type="set_checked", id=1, checked=False)),
                             (replace(self.node, role=50015, range_value=10, checked=None),
                              dict(type="set_range", id=1, value=10))):
            self.snap.controls = (node,)
            self.el.evaluate.side_effect = [[10, 20, 20, 20], True, True]
            self.assertTrue(web.invoke(self.page, self.snap, node, action, self.stop, before_apply=commit))
            self.assertFalse(self.el.evaluate.call_args.args[1]["apply"])
        commit.assert_not_called()

    def test_button_is_pending_until_its_business_effect_is_checked(self):
        """执行页面点击后不冒认业务已经成功。"""
        node = replace(self.node, role=50000, checked=None)
        self.snap.controls = (node,)
        self.assertFalse(web.invoke(self.page, self.snap, node, self.action, self.stop))

    def test_mask_blocks_gesture_and_overlapping_id_before_dom(self):
        """重新使用的编号和坐标都不可穿过隐私遮罩，拒绝时不接触页面。"""
        self.snap.redactions = ((-295, 155, -280, 165),)
        self.snap.image = "fixture"
        with self.assertRaisesRegex(d.DesktopError, "遮挡|遮罩"):
            web.invoke(self.page, self.snap, None, dict(type="scroll", x=500, y=500, steps=-2), self.stop)
        with self.assertRaisesRegex(d.DesktopError, "遮挡|遮罩"):
            self.invoke()
        self.page.evaluate.assert_not_called()
        self.page.evaluate_handle.assert_not_called()
        self.el.evaluate.assert_not_called()

    def test_scroll_relative_to_render_area_and_effect(self):
        """页面坐标按原渲染区映射，滚动未生效不报告成功。"""
        self.snap.rect = self.snap.viewport_rect
        self.snap.image = "fixture"
        target = self.page.evaluate_handle.return_value
        target.evaluate.side_effect = [True, True, True, False]
        action = dict(type="scroll", x=500, y=500, steps=-2)
        self.assertTrue(web.invoke(self.page, self.snap, None, action, self.stop))
        arg = self.page.evaluate_handle.call_args.args[1]
        self.assertEqual((arg["x"], arg["y"], arg["amount"]), (400, 249.6, 192))
        with self.assertRaisesRegex(d.DesktopError, "预期的滚动"):
            web.invoke(self.page, self.snap, None, dict(action, type="hscroll", steps=-1), self.stop)
        self.assertEqual(self.page.evaluate_handle.call_args.args[1]["amount"], -96)
        self.assertEqual(target.dispose.call_count, 2)
        self.page.mouse.wheel.assert_not_called()

    def test_drag_release_on_cancellation_and_recheck_before_each_step(self):
        """按下后停止必须释放页面按键，不继续发送移动事件。"""
        self.snap.rect = self.snap.viewport_rect
        self.snap.image = "fixture"
        node = replace(self.node, role=50015, range_value=40, box=(-200, 400, 200, 425), checked=None)
        self.snap.controls = (node,)
        self.page.frames = [self.page.frames[0]]
        self.page.frames[0].get_by_role.return_value.element_handles.return_value = [self.el]
        self.el.bounding_box.return_value = dict(x=160, y=240, width=320, height=20)
        self.el.evaluate.side_effect = [[160, 240, 320, 20], True, True, True, True]
        self.page.mouse.down.side_effect = self.stop.set
        check = Mock()
        action = dict(type="drag", x=360, y=500, to_x=500, to_y=500)
        with self.assertRaises(d.DesktopError):
            web.invoke(self.page, self.snap, node, action, self.stop, before_apply=check)
        self.assertEqual(check.call_count, 2)
        self.page.mouse.move.assert_called_once()
        self.page.mouse.up.assert_called_once()

    def test_drag_checks_final_value_after_page_release(self):
        """页面轨迹与最后的 DOM 核验分开检查。"""
        self.snap.rect = self.snap.viewport_rect
        action = dict(type="drag", x=360, y=500, to_x=500, to_y=500)
        guard = Mock()
        stop = Mock()
        stop.is_set.return_value = False
        self.el.evaluate.side_effect = None
        self.el.evaluate.return_value = True
        self.assertTrue(gestures.drag(self.page, self.el, self.snap, {}, action, 1.25, stop, guard))
        self.assertEqual(guard.call_count, 14)
        self.assertEqual(self.page.mouse.move.call_count, 13)
        self.assertEqual(self.el.evaluate.call_args.args[1]["phase"], "end")
        self.page.mouse.up.assert_called_once()
        stop.progress.assert_called_with(1, False)

    @unittest.skipUnless(shutil.which("node"), "Optional JavaScript runtime")
    def test_page_gestures_in_memory(self):
        """固定脚本选择最近可滚容器，验证同一滑块起点和终点，拒绝遮挡或状态变化。"""
        source = """const assert=require('node:assert/strict');
        const scroll=""" + gestures._SCROLLER + """;
        const drag=""" + gestures._SLIDER + """;
        const root={isConnected:true,scrollTop:0,scrollHeight:1000,clientHeight:100,
          scrollBy({top}){this.scrollTop+=top}};
        const panel={...root,parentElement:root,closest:()=>null};
        let hit=panel;
        const document={scrollingElement:root,elementFromPoint:()=>hit,querySelector:()=>null};
        const getComputedStyle=()=>({overflowY:'auto',visibility:'visible',opacity:'1',
          direction:'ltr',writingMode:'horizontal-tb',transform:'none'});
        const action={x:20,y:20,horizontal:false,amount:96};
        const go=scroll(action);
        assert.equal(go(),true);
        assert.equal(panel.scrollTop,96);
        assert.equal(root.scrollTop,0);
        assert.equal(go(),false);
        const next=scroll(action);
        panel.scrollTop=900;
        assert.equal(next(),false);
        assert.equal(scroll(action),null);
        panel.scrollTop=150;
        const stale=scroll(action);
        hit={...panel};
        assert.equal(stale(),false);
        hit={closest:()=>true};
        assert.equal(scroll(action),null);
        const slider={isConnected:true,type:'range',min:'0',max:'100',valueAsNumber:25,
          getBoundingClientRect:()=>({x:0,y:10,width:220,height:20}),matches:()=>false,closest:()=>null};
        hit=slider;
        const p={phase:'start',path:[[60,20],[110,20]],local:[0,10,220,20],previous:25};
        assert.equal(drag(slider,p),true);
        assert.equal(drag(slider,{...p,phase:'end'}),false);
        slider.valueAsNumber=50;
        assert.equal(drag(slider,p),false);
        assert.equal(drag(slider,{...p,phase:'end'}),true);
        hit=panel;
        assert.equal(drag(slider,{...p,phase:'moving'}),false);
        """
        subprocess.run([shutil.which("node"), "-"], input=source, text=True, encoding="utf8", check=True, timeout=6)

    @unittest.skipUnless(shutil.which("node"), "Optional JavaScript runtime")
    def test_fixed_script_preconditions(self):
        source = (
            """
        const assert=require('node:assert/strict');
        const readback="""
            + web._READBACK
            + ";const apply=" + web._APPLY
            + """;
        const p={name:'Grid',role:'checkbox',checked:false,apply:true,local:[0,0,10,10]};
        let n=0;
        const HTMLElement={prototype:{click(){n++; if(this.type==='checkbox') this.checked=!this.checked}}};
        const document={getElementById:()=>null,querySelector:()=>null,elementFromPoint:()=>el};
        const getComputedStyle=()=>({opacity:'1',visibility:'visible'});
        const el={localName:'input',type:'checkbox',checked:false,isConnected:true,
          getAttribute:()=>null,hasAttribute:()=>false,innerText:'Grid',
          matches:q=>q==='input,button',closest:()=>null,contains:x=>x===el,
          getBoundingClientRect:()=>({x:0,y:0,width:10,height:10})};
        assert.equal(apply(el,p),true);
        assert.equal(el.checked,true);
        assert.equal(readback(el,p),true);
        el.checked=false;
        assert.equal(readback(el,p),false);
        assert.equal(n,1);
        for(const v of [{form:{}},{checked:true},{type:'password'},{onclick:'form.submit()'},
          {closest:()=>({})},{name:'N',innerText:'N'},{contains:()=>false}]){
          assert.equal(apply({...el,...v},p),false)
        }
        const button={...el,type:'button',localName:'button'};
        const cmd={...p,role:'button'};
        for(const v of [{onclick:'window.open(path)'},{onclick:'location.href = path'},
             {hasAttribute:key=>key==='download'},{form:{}},{getAttribute:k=>k==='type'?'submit':null}]){
          assert.equal(apply({...button,...v},cmd),false);
        }
        assert.equal(apply(button,{...cmd,apply:false}),true);
        assert.equal(n,1);
        const events=[];
        class Event { constructor(type){this.type=type} }
        class HTMLInputElement {
          set value(x){this.value=x}
          set valueAsNumber(x){this.valueAsNumber=x}
          setSelectionRange(a,b,dir){
            this.selectionStart=a;
            this.selectionEnd=b;
            this.selectionDirection=dir;
          }
        }
        const input={...el,type:'text',value:'',autocomplete:'off',maxLength:4,
                     dispatchEvent:ev=>events.push(ev.type)};
        const edit={...p,role:'textbox',text:'春日计划'};
        for(const v of [{value:'existing'},{readOnly:true},{autocomplete:'username'},
            {maxLength:2},{type:'file'},{onchange:'fetch(path)'},{oninput:'submit()'}]){
          assert.equal(apply({...input,...v},edit),false);
        }
        assert.equal(apply(input,{...edit,apply:false}),true);
        assert.equal(input.value,'');
        assert.equal(apply(input,edit),true);
        assert.equal(input.value,'春日计划');
        assert.deepEqual(events,['input','change']);
        const text={...input,value:'A😀é last',selectionStart:1,selectionEnd:1,
          focus:()=>assert.fail('no focus'),dispatchEvent:()=>assert.fail('no input')};
        const key=key=>apply(text,{...edit,type:'key',key});
        assert.equal(key('shift+right'),true);
        assert.deepEqual([text.selectionStart,text.selectionEnd],[1,3]);
        assert.equal(key('shift+right'),true);
        assert.deepEqual([text.selectionStart,text.selectionEnd],[1,5]);
        assert.equal(key('ctrl+a'),true);
        assert.deepEqual([text.selectionStart,text.selectionEnd],[0,10]);
        assert.equal(key('end'),true);
        assert.equal(key('ctrl+left'),true);
        assert.deepEqual([text.selectionStart,text.selectionEnd],[6,6]);
        assert.equal(key('shift+home'),true);
        assert.equal(text.selectionDirection,'backward');
        assert.equal(key('shift+right'),true);
        assert.deepEqual([text.selectionStart,text.selectionEnd],[1,6]);
        assert.equal(key('enter'),false);
        assert.equal(apply({...text,type:'password'},{...edit,type:'key',key:'ctrl+a'}),false);
        const slider={...input,type:'range',valueAsNumber:20,
          cloneNode:()=>({validity:{valid:true},set valueAsNumber(n){this.n=Math.min(100,n)},
            get valueAsNumber(){return this.n}})};
        const range={...p,type:'set_range',role:'slider',previous:20,wanted:85};
        assert.equal(apply(slider,{...range,previous:21}),false);
        assert.equal(apply(slider,{...range,wanted:101}),false);
        assert.equal(apply(slider,{...range,apply:false}),true);
        assert.equal(slider.valueAsNumber,20);
        assert.equal(apply(slider,range),true);
        assert.equal(slider.valueAsNumber,85);
        assert.deepEqual(events,['input','change','input','change']);
        assert.equal(apply({...input,value:'',dispatchEvent(){this.value=''}},edit),false);
        assert.equal(apply(el,{...p,type:'set_checked',wanted:false}),true);
        assert.equal(el.checked,false);
        document.querySelector=()=>el;
        assert.equal(apply(el,p),false);
        assert.equal(n,1);
        """
        )
        subprocess.run(
            [shutil.which("node"), "-"], input=source, text=True, encoding="utf8", check=True, timeout=6
        )
