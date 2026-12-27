"""合成收音与窗口，独立无头 Chrome 的真实页面。只操作进程自建的本机测试页。"""

from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from nowtime.adapters.apps.browser import gestures, handler
from nowtime.adapters.windows import handler as win
from nowtime.application import coordination
from tests.apps.fixtures.browser import _BROWSER
from tests.duplex.test_early_steps import FirstStep


def scenario(page, *, cancel=False, late=False):
    """从增量转写、页面认领走到真实滚动和定稿。只替换 Windows 窗口与浏览器归属。"""
    page.set_content('<body style="margin:0"><div style="height:4000px">离线测试</div></body>')
    page.evaluate("window.scrollTo(0, 0)")
    rect = (0, 0, 800, 500)
    surface = SimpleNamespace(viewport_rect=rect, rect=rect)
    fixture = FirstStep()
    fixture.setUp()
    nav, owner = fixture.nav, fixture.owner
    words = "页面向下滚动，然后检查协作窗口勾选状态"

    def deliver(snap, action, stop):
        """窗口坐标已换算为测试页视口，保留实际写前检查和偏移回读。"""
        def check():
            if cancel:
                owner.voice_turns.stamp("partial", "先别动")
            stop.before_write()

        return gestures.scroll(page, surface, action, 1, stop, check)

    try:
        nav.toggle(fixture.s)
        owner.voice_turns.stamp("onset")
        owner.voice_turns.stamp("partial", words)
        nav.listen(owner, words, monotonic())
        assert not owner.launch.called
        sleep(.31)
        fixture.show()
        nav.listen(owner, words, monotonic())
        owner.launch.assert_called_once()
        worker, = owner.launch.call_args.args
        with (patch.object(fixture.plugin, "prepare_scroll", return_value=dict(type="scroll", steps=-1, x=500, y=500)),
              patch.object(fixture.plugin, "inspect", return_value=fixture.cap),
              patch.object(handler.controls, "is_browser", return_value=True),
              patch.object(win.background, "execute", side_effect=deliver)):
            worker()
        job, result = fixture.post.call_args.args[-1]
        assert owner.action_fence.released.is_set()
        if cancel:
            assert result.error and result.submission == "未发出"
        else:
            assert not result.error and result.effect == "已满足" and result.submission == "已受理"
        offset = 0 if cancel else 96
        assert page.evaluate("window.scrollY") == offset
        if late:
            coordination.direct(owner, "暂停")
        nav.deliver(owner, job, result)
        if not late:
            owner.voice_turns.stamp("final", words)
            coordination.direct(owner, words)
        if not (late or cancel):
            owner.start.assert_called_once_with("检查协作窗口勾选状态")
        else:
            owner.start.assert_not_called()
        nav.deliver(owner, job, result)
        owner.direct.assert_not_called()
        assert page.evaluate("window.scrollY") == offset
        print(f"定稿前偏移 {offset}，提交前改口 {cancel}，回执前停止 {late}，后续派发 {owner.start.call_count}")
    finally:
        fixture.doCleanups()


def main():
    """只启动临时浏览器，无用户配置和网络页面。"""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=_BROWSER["chrome"], headless=True,
                                     args=["--disable-background-networking", "--no-first-run"])
        try:
            page = browser.new_page(offline=True, viewport={"width": 800, "height": 500})
            scenario(page)
            scenario(page, cancel=True)
            scenario(page, late=True)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
