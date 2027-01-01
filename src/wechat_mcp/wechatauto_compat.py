# -*- coding: utf-8 -*-
"""运行时兼容补丁：让 wechatauto-replica 1.3.0.17 认新版微信的聊天输入区。

上游 _layout 只认面板类 mmui::ChatInputView 和 AutomationId 末段 chat_input_field；
微信 4.2.2.16 是 mmui::RedesignChatInputView + mmui::RedesignChatInputField（末段 input_field_）。
在 import wechatauto 之后调用 install()：替换 uia_driver._layout（以及 _uia_send 里按值导入的引用），
并扩展 CHAT_INPUT_AIDS 供 guia._uia_input_box 做坐标读取。不改 site-packages；旧版控件仍走上游逻辑。
"""
import time

_installed = False
_INPUT_CLASS = 'mmui::RedesignChatInputField'
_INPUT_LEAF = 'input_field_'
_PANEL_CLASS = 'mmui::RedesignChatInputView'
_SEND_LABELS = ('发送', 'Send')
_PRUNE_CLASSES = ('mmui::RecyclerListView', 'mmui::XTableView', 'mmui::TimeLineListView')


def _supplement(ud, win, *, timeout, max_nodes):
    """新版布局：在同一条 mmui::RedesignChatInputView 下找唯一的输入框与发送按钮。"""
    stats = {}
    deadline = time.monotonic() + timeout
    prune = lambda c: c.ClassName in _PRUNE_CLASSES
    edits, buttons = [], []
    panel = None
    panel_depth = -1
    try:
        for c, depth in ud._walk_controls(win, deadline=deadline, max_nodes=max_nodes, stats=stats, prune=prune):
            if depth <= panel_depth:
                panel, panel_depth = None, -1
            try:
                cls, kind = c.ClassName, c.ControlTypeName
                if cls == _PANEL_CLASS:
                    panel, panel_depth = c, depth
                if kind not in ('EditControl', 'ButtonControl') or c.IsOffscreen:
                    continue
                if kind == 'EditControl' and cls == _INPUT_CLASS and ud._leaf_id(c) == _INPUT_LEAF:
                    edits.append((c, depth, panel))
                elif panel is not None and kind == 'ButtonControl' and (c.Name or '').strip() in _SEND_LABELS:
                    buttons.append((c, depth, panel))
            except Exception:
                continue
    except Exception:
        return None, None
    if stats.get('truncated') or len(edits) != 1 or len(buttons) != 1:
        return None, None
    edit, edit_depth, edit_panel = edits[0]
    button, button_depth, button_panel = buttons[0]
    if edit_panel is None or button_panel is None:
        return None, None
    key = ud._control_key
    if key(edit_panel) != key(button_panel) or key(edit_panel) == key(edit):
        return None, None
    return edit, button, (edit_depth, button_depth)


def _make_layout(ud):
    orig = ud._layout

    def layout(win, *, max_nodes=1500, timeout=3.0, diagnostic=False):
        anchors, stats = orig(win, max_nodes=max_nodes, timeout=timeout, diagnostic=diagnostic)
        if stats.get('modern') and 'chat_input' in anchors and 'send_button' in anchors:
            return anchors, stats
        if stats.get('truncated') or stats.get('ambiguous'):
            return anchors, stats
        edit, button, depths = _supplement(ud, win, timeout=timeout, max_nodes=max_nodes)
        if edit is None:
            return anchors, stats
        # 上游已靠扩展后的 CHAT_INPUT_AIDS 认到输入框，但没认到新面板与发送按钮；这里补齐配对。
        anchors['chat_input'] = edit
        anchors['send_button'] = button
        stats['modern'] = True
        stats['merged'] = True
        out_depths = dict(stats.get('depths') or {})
        out_depths['chat_input'], out_depths['send_button'] = depths
        stats['depths'] = out_depths
        return anchors, stats

    layout._compat = True
    return layout


def install():
    """幂等；必须在 wechatauto 已导入之后、WeChat()/WeChatUIA 调用之前执行。"""
    global _installed
    if _installed:
        return
    from wechatauto import uia_driver as ud
    from wechatauto import _uia_send as us

    if _INPUT_LEAF not in ud.CHAT_INPUT_AIDS:
        ud.CHAT_INPUT_AIDS = tuple(ud.CHAT_INPUT_AIDS) + (_INPUT_LEAF,)
    patched = _make_layout(ud)
    ud._layout = patched
    us._layout = patched
    _installed = True


def is_installed():
    return _installed
