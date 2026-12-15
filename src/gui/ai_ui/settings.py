"""Manage AI profiles and locally persisted API keys."""

from ...translations import text as tr

from aqt.qt import *

from ..base import Dialog
from .layout import build_settings_layout
from ...service.ai_config import PRESETS, new_profile, profiles, save_profiles, session_key
import json
from ...service.ai_support.parameters import parameters_for, defaults as parameter_defaults, endpoint, protocol, endpoint_protocol
from ...service.ai_keys import key_store_path
from ...service.ai_models import MODEL_SOURCES
from ...service.ai_support import cli


def profile_label(name, provider, key):
    if provider in cli.CLI or key:
        return name
    return name + ' (' + tr('缺失 API Key') + ')'


class AISettingsDialog(Dialog):
    def __init__(self, parent):
        super().__init__(parent, tr('AI 设置'))
        self.resize(980, 700)
        self.items = profiles()
        self._keys_locked = False
        try:
            self.keys = {item['id']: session_key(item['id']) for item in self.items if item['provider'] not in cli.CLI}
        except ValueError as error:
            QMessageBox.warning(self, tr('API Key 读取失败'), str(error))
            self.keys = {}
            self._keys_locked = True
        self.current = -1
        build_settings_layout(self)
        for item in self.items:
            self.list.addItem(profile_label(item['name'], item['provider'], self.keys.get(item['id'])))
        if self.items:
            self.list.setCurrentRow(0)
        else:
            self.add_profile()
        self.watch_changes(self.current_values)
        self.key.textChanged.connect(lambda *_: self.update_name(self.name.text()))
        self.update_name(self.name.text())

    def current_values(self):
        from copy import deepcopy
        self.capture()
        return deepcopy((self.items, self.keys))

    def open_settings_folder(self):
        try:
            folder = key_store_path().parent
            folder.mkdir(parents=True, exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                raise OSError()
        except OSError:
            QMessageBox.warning(self, tr('提示'), tr('无法打开配置目录，请检查文件夹权限。'))

    def retry_credentials(self):
        try:
            keys = {item['id']: session_key(item['id']) for item in self.items if item['provider'] not in cli.CLI}
        except ValueError as error:
            QMessageBox.warning(self, tr('API Key 读取失败'), str(error))
            return
        self.keys = keys
        self._keys_locked = False
        selected, self.current = self.current, -1
        self.select_profile(selected)
        self.reset_keys.hide()
        for index, item in enumerate(self.items):
            self.list.item(index).setText(profile_label(item['name'], item['provider'], keys.get(item['id'])))

    def toggle_details(self, expanded):
        self.advanced.setVisible(expanded)
        self.details.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        if expanded:
            self._collapsed_height = self.height()
            available = self.screen().availableGeometry().height() - 40
            self.resize(self.width(), max(self.height(), min(available,
                        self.height() + self.advanced.sizeHint().height())))
        elif hasattr(self, '_collapsed_height'):
            self.resize(self.width(), self._collapsed_height)

    def update_name(self, text):
        if self.current >= 0:
            self.list.item(self.current).setText(profile_label(text.strip() or tr('未命名'),
                                                              self.provider.currentData(), self.key.text().strip()))

    def capture(self):
        if self.current < 0:
            return
        if self.provider.currentData() == 'custom' and self.address.text().strip() != getattr(self, '_format_address', ''):
            self.address_edited()
        item = self.items[self.current]
        item.update(name=self.name.text().strip(), provider=self.provider.currentData(),
                    base_url=self.address.text().strip(),
                    model=self.model.text().strip(), mode=self.mode.currentData(),
                    parameters=self.parameters.toPlainText(), endpoint_url=True,
                    skill=self.skill.toPlainText(), send_mode=self.send_mode.currentData())
        if item['provider'] == 'custom':
            item['interface_format'] = self.interface_format.currentData()
        else:
            item.pop('interface_format', None)
        item.pop('max_tokens', None)
        self.keys[item['id']] = self.key.text().strip()
        self.update_name(item['name'])

    def select_profile(self, index):
        self.capture()
        self.current = index
        if index < 0:
            return
        item = self.items[index]
        self.loading = True
        blocker = QSignalBlocker(self.provider)
        self.provider.setCurrentIndex(max(0, self.provider.findData(item['provider'])))
        blocker.unblock()
        for widget, key in [(self.name, 'name'), (self.address, 'base_url')]:
            widget.setText(endpoint(item) if key == 'base_url' else item.get(key, ''))
        self.model.set_provider(item['provider'], item.get('model', ''))
        self.key.setText(self.keys.get(item['id'], ''))
        try:
            mode = protocol(item)
        except ValueError:
            mode = item.get('mode', 'responses')
        self.mode.setCurrentIndex(max(0, self.mode.findData(mode)))
        self.interface_format.setCurrentIndex(max(0, self.interface_format.findData(mode)))
        self.send_mode.setCurrentIndex(max(0, self.send_mode.findData(item.get('send_mode', 'field'))))
        params = item['parameters'] if 'parameters' in item else parameters_for(item)
        self.parameters.setPlainText(params if isinstance(params, str) else json.dumps(params, ensure_ascii=False, indent=2))
        self.skill.setPlainText(item.get('skill', ''))
        self._parameter_mode = self.mode.currentData()
        self._parameter_model = self.model.text().strip()
        self._format_address = self.address.text().strip()
        self.loading = False
        self.refresh_options()

    def address_edited(self):
        self._format_address = self.address.text().strip()
        mode = endpoint_protocol(self.address.text().strip())
        if mode is None:
            return  # Report incomplete/unsupported addresses when saving.
        if self.provider.currentData() == 'custom' and mode != 'interactions':
            self.interface_format.setCurrentIndex(self.interface_format.findData(mode))
        self.mode.setCurrentIndex(self.mode.findData(mode))

    def interface_changed(self, *_):
        if not self.loading and self.provider.currentData() == 'custom':
            self._format_address = self.address.text().strip()
            self.mode.setCurrentIndex(self.mode.findData(self.interface_format.currentData()))

    def check_cli(self):
        provider = self.provider.currentData()
        if provider not in cli.CLI:
            return
        path = cli.executable(provider)
        self.cli_status.setText(tr('已找到 %s') % path if path else
                                tr('未找到 %s，请安装 CLI 并重启 Anki。') % cli.CLI[provider])
        if provider == 'claude_cli':
            url, login = 'https://code.claude.com/docs/en/setup', 'claude auth login'
        else:
            url, login = 'https://developers.openai.com/codex/cli/', 'codex login'
        self.cli_help.setText('<a href="%s">%s</a> · %s <b>%s</b><br>%s' % (
            url, tr('官方安装指南'), tr('在终端登录'), login,
            tr('使用 CLI 的身份验证和额度。所选内容将发送给对应服务，插件不保存 CLI 登录凭证。')))

    def reset_parameters(self):
        defaults = parameter_defaults(self.provider.currentData(), self.mode.currentData(), self.model.text())
        self.parameters.setFocus()
        self.parameters.selectAll()
        self.parameters.insertPlainText(json.dumps(defaults, ensure_ascii=False, indent=2))

    def refresh_options(self, *_):
        if self.loading:
            return
        provider = self.provider.currentData()
        if getattr(self, '_shown_provider', None) != provider:
            self._shown_provider = provider
            is_cli = provider in cli.CLI
            for widget in self.http_widgets:
                widget.setVisible(not is_cli)
            if is_cli:
                self.details.setChecked(False)
                self.check_cli()
            self.details.setVisible(not is_cli)
            self.cli_box.setVisible(is_cli)
        url = MODEL_SOURCES.get(provider)
        self.model_catalog.setVisible(bool(url))
        self.model_catalog.setText('<a href="%s">%s</a>' % (url, tr('官方模型列表')) if url else '')
        self.interface_label.setVisible(provider == 'custom')
        self.interface_row.setVisible(provider == 'custom')
        mode = self.mode.currentData()
        previous = getattr(self, '_parameter_mode', mode)
        model = self.model.text().strip()
        previous_model = getattr(self, '_parameter_model', model)
        if previous != mode or previous_model != model:
            previous_defaults = parameter_defaults(provider, previous, previous_model)
            suggested = parameter_defaults(provider, mode, model)
            try:
                current = json.loads(self.parameters.toPlainText())
            except ValueError:
                current = None
            if current == previous_defaults and suggested != previous_defaults:
                self.parameters.setPlainText(json.dumps(suggested, ensure_ascii=False, indent=2))
        self._parameter_mode = mode
        self._parameter_model = model
        notes = {
            'deepseek': (tr('DeepSeek Responses 使用 reasoning.effort；none 关闭思考，high 表示较高思考强度，支持范围以模型为准。')
                         if mode == 'responses' else tr('DeepSeek Chat 使用 thinking.type 开关思考，reasoning_effort 调整强度。')),
            'qwen': (tr('Qwen Responses 使用 reasoning.effort；none 关闭思考，high 等档位以模型支持范围为准。')
                     if mode == 'responses' else tr('Qwen Chat 使用 enable_thinking 开关思考。')) + '\n' +
                    tr('百炼地域或业务空间可能使用专属域名，请填写控制台对应的完整地址。'),
            'gemini': tr('Gemini 默认使用官方 Interactions；generation_config 中填写 temperature 和 thinking_level。minimal 不等于关闭思考，支持范围取决于模型。'),
            'claude': tr('Claude 使用 Messages 接口。max_tokens 限制总输出，部分模型不允许关闭思考或设置温度。'),
        }
        fallback = (tr('Messages 使用 system 和 messages；输出上限使用 max_tokens，其他参数以服务器说明为准。')
                    if mode == 'messages' else tr('Responses 使用 reasoning.effort；Chat 使用 reasoning_effort。'))
        self.hint.setText(notes.get(provider, fallback) +
                          '\n' + tr('预填参数仅为示例，不同模型支持范围不同，可自由增删；JSON 中不要写备注。限速、重试及超时在插件设置的 AI 设置中调整。'))

    def apply_preset(self):
        self.loading = True
        name, address, mode = PRESETS[self.provider.currentData()]
        self.name.setText(name)
        self.address.setText(address)
        self.model.set_provider(self.provider.currentData())
        # A provider change must never reuse the previous provider's credential.
        self.key.clear()
        self.mode.setCurrentIndex(self.mode.findData(mode))
        self.interface_format.setCurrentIndex(max(0, self.interface_format.findData(mode)))
        self.parameters.setPlainText(json.dumps(parameter_defaults(self.provider.currentData(), mode), ensure_ascii=False, indent=2))
        self._parameter_mode = mode
        self._parameter_model = ''
        self._format_address = self.address.text().strip()
        self.loading = False
        self.refresh_options()

    def add_profile(self):
        self.capture()
        item = new_profile()
        self.items.append(item)
        self.list.addItem(item['name'])
        self.list.setCurrentRow(len(self.items) - 1)

    def remove_profile(self):
        index = self.current
        if index < 0:
            return
        blocker = QSignalBlocker(self.list)
        self.keys.pop(self.items[index]['id'], None)
        del self.items[index]
        self.list.takeItem(index)
        self.current = -1
        blocker.unblock()
        if self.items:
            self.list.setCurrentRow(min(index, len(self.items) - 1))
            if self.current < 0:
                self.select_profile(self.list.currentRow())
        else:
            for widget in (self.name, self.address, self.key):
                widget.clear()
            self.model.setText('')
            self.skill.clear()

    def accept(self):
        if self._keys_locked:
            QMessageBox.warning(self, tr('AI 配置未保存'), tr('无法读取系统凭证，请先允许系统访问并重试。原配置未更改。'))
            return
        if self.provider.currentData() != 'custom' and self.provider.currentData() not in cli.CLI:
            self.address_edited()
        self.capture()
        try:
            save_profiles(self.items, self.keys)
        except ValueError as error:
            if self.provider.currentData() in cli.CLI:
                self.model.setFocus()
            else:
                self.details.setChecked(True)
                self.parameters.setFocus()
            QMessageBox.warning(self, tr('AI 配置未保存'), str(error))
            return
        super().accept()
