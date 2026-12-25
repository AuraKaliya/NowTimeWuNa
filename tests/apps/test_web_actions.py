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


class WebActions(unittest.TestCase):
    def setUp(self):
        self.node = d.Control(
            50002, "复选框", "显示网格", (-300, 150, -275, 175), (1, 2), True, False, False
        )
        self.snap = SimpleNamespace(
            title="测试页",
            controls=(self.node,),
            created=monotonic(),
            viewport_rect=(-400, 100, 600, 725),
        )
        self.action = {"type": "click", "id": 1}
        self.stop = Event()
        self.el = Mock()
        self.el.is_visible.return_value = True
        self.el.is_enabled.return_value = True
        self.el.bounding_box.return_value = {"x": 80, "y": 40, "width": 20, "height": 20}
        self.el.evaluate.side_effect = [[10, 20, 20, 20], True, True]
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
        self.assertTrue(self.el.evaluate.call_args.args[1]["apply"])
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
        script, p = self.el.evaluate.call_args.args
        self.assertEqual(script, web._APPLY)
        self.assertNotIn("春日计划", script)
        self.assertEqual(p["text"], "春日计划")
        self.el.fill.assert_not_called()

    @unittest.skipUnless(shutil.which("node"), "Optional JavaScript runtime")
    def test_fixed_script_preconditions(self):
        source = (
            """
        const assert=require('node:assert/strict');
        const apply="""
            + web._APPLY
            + """;
        const p={name:'Grid',role:'checkbox',checked:false,apply:true,local:[0,0,10,10]};
        let n=0;
        const HTMLElement={prototype:{click(){n++}}};
        const document={getElementById:()=>null,querySelector:()=>null,elementFromPoint:()=>el};
        const getComputedStyle=()=>({opacity:'1',visibility:'visible'});
        const el={localName:'input',type:'checkbox',checked:false,isConnected:true,
          getAttribute:()=>null,hasAttribute:()=>false,innerText:'Grid',
          matches:q=>q==='input,button',closest:()=>null,contains:x=>x===el,
          getBoundingClientRect:()=>({x:0,y:0,width:10,height:10})};
        assert.equal(apply(el,p),true);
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
        class HTMLInputElement {set value(x){this.value=x}}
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
        document.querySelector=()=>el;
        assert.equal(apply(el,p),false);
        assert.equal(n,1);
        """
        )
        subprocess.run(
            [shutil.which("node"), "-"], input=source, text=True, encoding="utf8", check=True, timeout=6
        )
