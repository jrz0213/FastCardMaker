# -*- coding:utf-8 -*-
"""Small settings tabs; global AI styling is applied by successful query writes."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from aqt import mw
from aqt.qt import *
from ..context import config
from ..lang import _
from ..translations import text as tr
from ..i18n import languages
from ..utils.ai_format import DEFAULT_CSS, global_css, rules
from .base import Dialog
from .help_widgets import with_help
from ..service.ai_config import DEFAULT_CONNECT_TIMEOUT, MAX_TIMEOUT, ai_send_rate, transport_settings, save_transport
from ..service.ai_support.parameters import parse_parameters
from ..service import tts_cloud, tts_runtime, tts_transfer


TTS_WEB_PRESETS = tts_cloud.PRESETS
QWEN_LOCAL = '本地 TTS'
TTS_SCRIPT_HELP = (
    '用 def 定义 fastcm_tts(txt, path)。\n'
    'txt 是要朗读的文字，path 是插件指定的绝对文件路径，两者都是字符串。\n'
    '按 path 的扩展名写入 PCM WAV 或 MP3，写完后 return path。模型、音色和合成过程由脚本决定。'
)


class SettingDialog(Dialog):
    def __init__(self, parent, title=None, tts_only=False):
        super().__init__(parent, title or _('SETTINGS'))
        self.tts_only = tts_only
        self.resize(700, 650)
        outer = QVBoxLayout(self)
        tabs = self.settings_tabs = QTabWidget()
        outer.addWidget(tabs)
        if tts_only:
            self.resize(900, 640)
            self.tts_tab = tabs.addTab(self.build_tts_page(), tr('语音合成'))
            tabs.tabBar().hide()
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            buttons.accepted.connect(self.accept)
            buttons.rejected.connect(self.reject)
            outer.addWidget(buttons)
            self.watch_changes(self.widget_values)
            return
        general = QWidget()
        general_layout = QVBoxLayout(general)
        self.language_combo = QComboBox()
        self.language_combo.addItem(tr('跟随 Anki'), '')
        for code, name in languages():
            self.language_combo.addItem(name, code)
        self.language_combo.setCurrentIndex(max(0, self.language_combo.findData(getattr(config, 'ui_language', ''))))
        form = QFormLayout()
        self.ai_send_mode = QComboBox()
        self.ai_send_mode.addItem(tr('每张卡片一次发送（默认）'), 'note')
        self.ai_send_mode.addItem(tr('每个字段分别发送'), 'field')
        self.ai_send_mode.setCurrentIndex(max(0, self.ai_send_mode.findData(getattr(config, 'ai_send_mode', 'note'))))
        form.addRow(tr('AI 发送方式'), with_help(self.ai_send_mode, tr('AI 发送方式'), tr(
            '按笔记发送：同一笔记使用同一 AI 连接的字段合并请求，减少重复输入。逐字段发送：每个目标字段单独请求。'
            '字段提示词支持多个 {{字段名}}；切换 AI 连接不会改写提示词。')))
        general_layout.addLayout(form)
        transport = transport_settings()
        for attr, label, low, high, value in (
            ('ai_rate', tr('每分钟发送数（全局）'), 1, 600, ai_send_rate()),
            ('ai_timeout', tr('请求超时'), 1, MAX_TIMEOUT, transport['timeout']),
            ('ai_connect_timeout', tr('连接超时'), 1, MAX_TIMEOUT, transport['connect_timeout']),
            ('ai_retries', tr('自动重试次数'), 0, 5, transport['retries'])):
            control = QSpinBox()
            control.setRange(low, high)
            control.setValue(value)
            if attr in ('ai_timeout', 'ai_connect_timeout'):
                control.setSuffix(tr(' 秒'))
            elif attr == 'ai_rate':
                control.setSuffix(tr(' 次/分钟'))
            setattr(self, attr, control)
            if attr == 'ai_retries':
                control = with_help(control, tr('请求参数'), tr(
                    '每分钟发送数：所有 AI 连接共用，按间隔平滑发送，未发送的请求排队等待。\n\n'
                    '连接超时：建立网络连接最多等待多久。请求超时：等待服务响应的超时设置。\n\n'
                    '自动重试：限流和临时服务错误时额外尝试的次数，0 表示不重试；密钥或参数错误不重试，网络超时不会盲目重发。'))
            form.addRow(label, control)
        timeout_help = QLabel(tr('超时设得太短可能降低 AI 请求的完成率。如果 AI 经常出错，可尝试增加连接超时和请求超时。'))
        timeout_help.setWordWrap(True)
        form.addRow(timeout_help)
        self.ai_markdown = QCheckBox(tr('解析 Markdown（标题、表格、列表等）'))
        self.ai_markdown.setChecked(bool(getattr(config, 'ai_markdown', True)))
        general_layout.addWidget(self.ai_markdown)
        self.ai_css_enabled = QCheckBox(tr('启用 CSS 注入（默认关闭）'))
        self.ai_css_enabled.setChecked(bool(getattr(config, 'ai_css_enabled', False)))
        general_layout.addWidget(with_help(self.ai_css_enabled, tr('内容格式与 CSS'), tr(
            'Markdown 将标题、表格和列表等内容转换为卡片可显示的 HTML。CSS 注入默认关闭，重点美化表格。\n\n'
            '全局 CSS 由勾选的笔记类型共用，类型默认全选，可按需取消；只有运行时实际成功写入笔记，才向该类型注入样式。'
            '只保存设置或查询未产生修改时不会注入。只更新插件标记的区块，保留其他 CSS，相同内容不重复插入。')))
        self.css_toggle = QToolButton()
        self.css_toggle.setText(tr('查看／编辑全局 CSS'))
        self.css_toggle.setCheckable(True)
        self.css_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.css_toggle.setArrowType(Qt.ArrowType.RightArrow)
        general_layout.addWidget(self.css_toggle)
        panel = self.css_panel = QWidget()
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        general_layout.addWidget(QLabel(tr('生效的笔记类型')))
        self.style_types = QListWidget()
        self.style_types.setStyleSheet('QListWidget::item { padding-left: 8px; }')
        self.style_types.setMaximumHeight(95)
        styles = getattr(config, 'ai_styles', {})
        styles = styles if isinstance(styles, dict) else {}
        for model in mw.col.models.all():
            item = QListWidgetItem(model['name'], self.style_types)
            item.setData(Qt.ItemDataRole.UserRole, model['id'])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if styles.get(str(model['id']), {}).get('enabled', True) else Qt.CheckState.Unchecked)
        general_layout.addWidget(self.style_types)
        self.style_css = QPlainTextEdit(global_css(config))
        self.style_css.setMinimumHeight(125)
        panel_layout.addWidget(self.style_css)
        panel.hide()
        self.css_toggle.toggled.connect(self._toggle_css)
        general_layout.addWidget(panel)
        general_layout.addStretch()
        def add_page(widget, title):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(widget)
            tabs.addTab(scroll, title)
        add_page(general, tr('AI 设置'))

        automatic = QWidget()
        auto_layout = QVBoxLayout(automatic)
        language_form = QFormLayout()
        language_form.addRow(tr('界面语言'), with_help(self.language_combo, tr('界面语言'), tr('保存后重新打开窗口以应用语言。')))
        auto_layout.addLayout(language_form)
        settings = getattr(config, 'auto_run', {})
        settings = settings if isinstance(settings, dict) else {}
        self.auto_enabled = QCheckBox(tr('启用定时制作'))
        self.auto_enabled.setChecked(bool(settings.get('enabled', False)))
        auto_layout.addWidget(with_help(self.auto_enabled, tr('定时制作'), tr(
            '只处理启用后新增笔记的空字段，使用对应类型的星标配置；没有有效星标时使用首份配置。'
            '只检查勾选的类型，上一批未结束时跳过本轮，Anki 关闭后停止。\n\n'
            '倒计时提示出现后可取消本轮，未操作则自动开始。此功能不会扫描并重做所有旧笔记。')))
        self.auto_panel = QWidget()
        schedule_layout = QVBoxLayout(self.auto_panel)
        schedule_layout.setContentsMargins(8, 0, 0, 0)
        interval = QHBoxLayout()
        interval.addWidget(QLabel(tr('检测间隔（分钟）')))
        self.auto_interval = QSpinBox()
        self.auto_interval.setRange(1, 1440)
        self.auto_interval.setValue(settings.get('interval_minutes', 5))
        interval.addWidget(self.auto_interval)
        schedule_layout.addLayout(interval)
        self.auto_models = QListWidget()
        self.auto_models.setStyleSheet('QListWidget::item { padding-left: 8px; }')
        self.auto_models.setMaximumHeight(160)
        selected = {str(v) for v in settings.get('model_ids', [])}
        for model in mw.col.models.all():
            conf = getattr(config, 'get_maps', lambda mid: {})(model['id'])
            choices = conf.get('list', []) if isinstance(conf, dict) else []
            index = conf.get('auto', 0) if isinstance(conf, dict) else 0
            index = index if type(index) is int and 0 <= index < len(choices) else 0
            choice = choices[index] if choices else {}
            name = choice.get('name', tr('配置 %s') % 1) if isinstance(choice, dict) else tr('配置 %s') % 1
            item = QListWidgetItem(model['name'] + ' · ' + name, self.auto_models)
            item.setData(Qt.ItemDataRole.UserRole, model['id'])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if str(model['id']) in selected else Qt.CheckState.Unchecked)
        schedule_layout.addWidget(QLabel(tr('勾选参与自动制作的笔记类型')))
        select = self.auto_select_all = QCheckBox(tr('全选／取消全选'))
        select.setTristate(True)
        select.setProperty('fastcm_ephemeral', True)
        select.clicked.connect(lambda checked: [self.auto_models.item(i).setCheckState(
            Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked) for i in range(self.auto_models.count())])
        def refresh_selection(*_):
            count = sum(self.auto_models.item(i).checkState() == Qt.CheckState.Checked for i in range(self.auto_models.count()))
            select.blockSignals(True)
            select.setCheckState(Qt.CheckState.Checked if count and count == self.auto_models.count() else
                                 Qt.CheckState.PartiallyChecked if count else Qt.CheckState.Unchecked)
            select.blockSignals(False)
        self.auto_models.itemChanged.connect(refresh_selection)
        refresh_selection()
        schedule_layout.addWidget(select)
        schedule_layout.addWidget(self.auto_models)
        self.auto_panel.setVisible(self.auto_enabled.isChecked())
        self.auto_panel.setEnabled(self.auto_enabled.isChecked())
        self.auto_enabled.toggled.connect(self.auto_panel.setVisible)
        self.auto_enabled.toggled.connect(self.auto_panel.setEnabled)
        auto_layout.addWidget(self.auto_panel)
        self.configuration_loaded = False
        from .backup_controls import build_controls
        build_controls(self, auto_layout)
        check_paths = QPushButton(tr('检查本机路径'))
        check_paths.clicked.connect(self.check_settings_paths)
        auto_layout.addWidget(check_paths, 0, Qt.AlignmentFlag.AlignLeft)
        auto_layout.addStretch()
        add_page(automatic, tr('通用设置'))

        advanced = QWidget()
        advanced_layout = QFormLayout(advanced)
        advanced_layout.addRow(with_help(QLabel(tr('词典查询')), tr('词典查询'), tr(
            '强制更新字段：允许空查询结果清空目标字段；不勾选时保留原内容。是否查询已有内容仍由字段映射中的“跳过有值项”控制。'
            '忽略声调：查询前去掉重音标记。忽略大小写：本地词典查找不区分大小写。\n\n'
            '线程数控制词典查询并行量，不改变 AI 的每分钟发送数。媒体模糊匹配用于严格路径未找到时尝试相近资源名，可能匹配到同名资源。'
            '音频缺失时先确认 MDD／资源完整，再尝试发送 HTML、JS 和原脚本让 AI 检查路径。\n\n'
            '单词填空格式中的 %s 表示单词；音频格式中的 {0} 表示媒体文件名。修改格式前保留对应占位符。')))
        for attr, label, key, default in (
            ('check_force_update', _('FORCE_UPDATE'), 'force_update', False),
            ('check_ignore_accents', _('IGNORE_ACCENTS'), 'ignore_accents', False),
            ('check_ighore_mdx_wordcase', _('IGNORE_MDX_WORDCASE'), 'ignore_mdx_wordcase', False),
            ('check_fuzzy_match', tr('媒体资源模糊匹配 (Fuzzy Match)'), 'fuzzy_match', False)):
            box = QCheckBox(label)
            box.setChecked(bool(getattr(config, key, default)))
            setattr(self, attr, box)
            advanced_layout.addRow(box)
        self.input_thread_number = QSpinBox()
        self.input_thread_number.setRange(1, 120)
        self.input_thread_number.setValue(config.thread_number)
        advanced_layout.addRow(_('THREAD_NUMBER'), self.input_thread_number)
        self.input_cloze_str = QLineEdit(getattr(config, 'cloze_str', '{{c1::%s}}'))
        self.input_sound_str = QLineEdit(config.sound_str)
        advanced_layout.addRow(_('CLOZE_WORD_FORMAT'), self.input_cloze_str)
        advanced_layout.addRow(_('SOUND_FORMAT'), self.input_sound_str)
        add_page(advanced, tr('词典设置'))
        tabs.tabBar().moveTab(2, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Reset)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.Reset).clicked.connect(self.reset)
        outer.addWidget(buttons)
        self.watch_changes(self.widget_values)

    def build_tts_page(self):
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        left = QVBoxLayout()
        self.tts_profile = QListWidget()
        self.tts_profile.setAccessibleName(tr('语音配置'))
        left.addWidget(self.tts_profile, 1)
        actions = QHBoxLayout()
        add_profile = QToolButton()
        add_profile.setText(tr('新增配置'))
        add_profile.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(add_profile)
        menu.addAction(tr(QWEN_LOCAL), lambda: self.add_tts_profile('qwen3'))
        menu.addSeparator()
        for provider, (label, *_defaults) in TTS_WEB_PRESETS.items():
            menu.addAction(label, lambda checked=False, key=provider: self.add_tts_profile(key))
        menu.addSeparator()
        menu.addAction(tr('脚本模式'), lambda: self.add_tts_profile('custom'))
        add_profile.setMenu(menu)
        actions.addWidget(add_profile)
        self.tts_delete = QPushButton(tr('删除配置'))
        self.tts_delete.clicked.connect(self.delete_tts_profile)
        actions.addWidget(self.tts_delete)
        left.addLayout(actions)
        self.tts_copy_prompt = QPushButton(tr('复制安装提示词'))
        self.tts_copy_prompt.clicked.connect(self.copy_tts_install_prompt)
        self.tts_paste_config = QPushButton(tr('粘贴生成的配置'))
        self.tts_paste_config.clicked.connect(self.paste_tts_configuration)
        self.tts_check_paths = QPushButton(tr('检查本机路径'))
        self.tts_check_paths.clicked.connect(self.check_tts_paths)
        left.addWidget(self.tts_check_paths)
        layout.addLayout(left, 1)

        engine = self.tts_engine = QWidget()
        right = QVBoxLayout(engine)
        right.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.tts_provider = QComboBox()
        self.tts_provider.addItem(tr(QWEN_LOCAL), 'qwen3')
        for provider, (label, *_defaults) in TTS_WEB_PRESETS.items():
            self.tts_provider.addItem(label, provider)
        self.tts_provider.addItem(tr('脚本模式'), 'custom')
        self.tts_name = QLineEdit()
        self.tts_name.textEdited.connect(self.rename_tts_profile)
        self.tts_connection = QComboBox()
        self.tts_connection.addItem(tr('本地引擎'), 'local')
        self.tts_connection.addItem(tr('脚本模式'), 'local-script')
        self.tts_connection.addItem(tr('云端服务'), 'service')
        self.tts_connection.setEnabled(False)
        self.tts_address = QLineEdit()
        self.tts_address.setToolTip(tr('云端接口必须与 API Key 的服务区域一致。'))
        self.tts_address.textEdited.connect(self.clear_tts_credentials_on_endpoint_change)
        self.tts_model = QComboBox()
        self.tts_model.setEditable(True)
        self.tts_model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.tts_language = QLineEdit()
        self.tts_key, self.tts_secret, self.tts_token = (QLineEdit() for _ in range(3))
        for control in (self.tts_key, self.tts_secret, self.tts_token):
            control.setEchoMode(QLineEdit.EchoMode.Password)
        self.tts_python = QComboBox()
        self.tts_python.setEditable(True)
        self.tts_python.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.tts_python.addItems(tts_runtime.available_python_executables())
        self.tts_python.setToolTip(tr('运行语音脚本的 Python 程序路径，例如 Windows 下虚拟环境里的 python.exe；应安装该模型所需依赖。'))
        self.tts_adapter = QLineEdit()
        self.tts_adapter.setToolTip(tr('实现 fastcm_tts(txt, path) 的 .py 脚本路径；也可选择“脚本代码”直接粘贴，由插件保存。'))
        self.tts_adapter.setAccessibleName(tr('Python 适配脚本'))
        self.tts_script_source = QComboBox()
        self.tts_script_source.addItem(tr('脚本地址'), 'file')
        self.tts_script_source.addItem(tr('脚本代码'), 'code')
        self.tts_script_source.currentIndexChanged.connect(self.update_tts_script_rows)
        self.tts_adapter_code = QPlainTextEdit()
        self.tts_adapter_code.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.tts_adapter_code.setPlaceholderText('def fastcm_tts(txt, path):\n    ...\n    return path')
        self.tts_adapter_code.setMaximumHeight(180)
        adapter_browse = QPushButton(tr('浏览…'))
        adapter_browse.clicked.connect(self.choose_tts_adapter)
        self.tts_adapter_row = QWidget()
        adapter_layout = QHBoxLayout(self.tts_adapter_row)
        adapter_layout.setContentsMargins(0, 0, 0, 0)
        adapter_layout.addWidget(self.tts_adapter, 1)
        adapter_layout.addWidget(adapter_browse)
        self.tts_adapter_test = QPushButton(tr('测试语音合成'))
        self.tts_adapter_test.clicked.connect(self.test_tts_adapter)
        self.tts_voice = QLineEdit()
        self.tts_device = QComboBox()
        self.tts_device.addItem(tr('自动选择'), 'auto')
        self.tts_device.addItem('CPU', 'cpu')
        self.tts_device.addItem('CUDA', 'cuda')
        form.addRow(tr('服务预设'), self.tts_provider)
        form.addRow(tr('配置名称'), self.tts_name)
        form.addRow(tr('连接方式'), self.tts_connection)
        form.addRow(tr('语音服务地址'), self.tts_address)
        self.tts_key_label = QLabel('API Key')
        form.addRow(self.tts_key_label, self.tts_key)
        form.addRow('Secret Access Key', self.tts_secret)
        form.addRow(tr('会话令牌（可选）'), self.tts_token)
        form.addRow(tr('本地运行设备'), self.tts_device)
        self.tts_model_label = QLabel()
        self.tts_model_label.setBuddy(self.tts_model)
        form.addRow(self.tts_model_label, self.tts_model)
        form.addRow(tr('Python 可执行文件'), self.tts_python)
        form.addRow(tr('脚本来源'), self.tts_script_source)
        form.addRow(tr('脚本地址'), self.tts_adapter_row)
        form.addRow(tr('脚本代码'), self.tts_adapter_code)
        form.addRow(tr('音色'), self.tts_voice)
        form.addRow(tr('发音语言'), self.tts_language)
        self.tts_details = QToolButton()
        self.tts_details.setText(tr('更多配置（Details）'))
        self.tts_details.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.tts_details.setArrowType(Qt.ArrowType.RightArrow)
        self.tts_details.setCheckable(True)
        advanced = QWidget()
        advanced_layout = QFormLayout(advanced)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        self.tts_parameters = QPlainTextEdit()
        self.tts_parameters.setPlaceholderText('{}')
        self.tts_parameters.setMaximumHeight(100)
        advanced_layout.addRow(tr('TTS 自定义参数（JSON）'), self.tts_parameters)
        parameter_help = QLabel(tr('留空使用引擎默认值。按所选引擎填写参数，模型、音色和连接信息在上面单独设置。'))
        parameter_help.setWordWrap(True)
        advanced_layout.addRow(parameter_help)
        advanced.hide()
        self.tts_details.toggled.connect(advanced.setVisible)
        self.tts_details.toggled.connect(lambda opened: self.tts_details.setArrowType(
            Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow))
        self.tts_form = form
        right.addLayout(form)
        test_actions = QHBoxLayout()
        test_actions.addWidget(self.tts_details)
        test_actions.addWidget(self.tts_adapter_test)
        test_actions.addStretch()
        test_actions.addWidget(self.tts_copy_prompt)
        test_actions.addWidget(self.tts_paste_config)
        right.addLayout(test_actions)
        right.addWidget(advanced)
        right.addStretch()
        self.tts_docs = QLabel()
        self.tts_docs.setOpenExternalLinks(True)
        self.tts_docs.setWordWrap(True)
        right.addWidget(self.tts_docs)
        media_help = QLabel(tr('音频统一保存到 Anki 媒体目录（collection.media）。开启媒体同步后，卡片引用的音频也会同步。'))
        media_help.setWordWrap(True)
        right.addWidget(media_help)
        layout.addWidget(engine, 3)
        self.tts_credentials = {}
        self.tts_code_drafts = {}
        self.tts_initial_code = {}
        self.tts_original_credentials = {}
        self.tts_credential_errors = set()
        self.tts_provider_loaded = None
        stored = getattr(config, 'data', {}).get('tts_settings', {})
        stored = stored if isinstance(stored, dict) else {}
        self.tts_profiles = {}
        self.tts_current = None
        if isinstance(stored.get('profiles'), list):
            for item in stored['profiles']:
                if isinstance(item, dict) and isinstance(item.get('id'), str) and item['id']:
                    name = item.get('name')
                    self.tts_profiles[item['id']] = dict(item, name=name if isinstance(name, str) and name.strip() else tr('语音配置'))
            self.refresh_tts_profiles(stored.get('selected_id'))
        else:
            self.add_tts_profile(stored.get('provider', 'dashscope'), stored)
        self.tts_profile.currentItemChanged.connect(self.select_tts_profile)
        self.tts_provider.currentIndexChanged.connect(self.change_tts_provider)
        return page

    def widget_values(self):
        if self.tts_only:
            return [self.tts_profile_settings(), self.tts_credentials, self.tts_code_drafts]
        return super().widget_values()

    def copy_tts_install_prompt(self):
        script = self.tts_provider.currentData() == 'custom'
        common = tr('请检查本机操作系统、内存、显卡、Python，以及是否已安装本地 TTS。优先考虑适合日常使用的通用模型，说明如何更换预设音色。根据本机操作系统、架构、显卡或芯片以及所选模型，查找兼容的加速实现或运行后端（例如 faster-qwen3-tts 之类的项目）。优先检查已有环境，核对具体版本与官方支持范围；如果没有合适的加速方案，请说明原因，说明与常规版本相比，速度和音质可能有哪些变化，区分预估和实测。先与我商量模型、加速和精度，等我确定后再安装或配置选定的 TTS，并实际测试语音合成。可以参考 Qwen3-TTS 的不同版本。不要修改已有 Anki 配置或删除文件。完成后请输出一个可复制的 JSON 对象，不包含密钥；本机文件路径必须是绝对路径并正确转义。')
        if script:
            detail = tr('使用脚本模式，返回 JSON：{"profile":{"name":"配置名称","provider":"custom","connection":"local-script","python":"Python绝对路径"},"script":"完整Python脚本代码"}。脚本定义 fastcm_tts(txt, path)，txt 是输入文字，path 是插件指定的音频绝对路径；脚本生成音频写入 path 并 return path。模型加载和依赖由脚本处理。请测试输出并说明实测耗时。')
        else:
            detail = tr('使用本地 Qwen3-TTS，比较 0.6B、1.7B、预设音色和 VoiceDesign 音色描述模型的适用场景。返回 JSON 对象，包含 name、provider（qwen3）、connection（local）、python、model、voice、device、parameters。device 使用 auto、cpu 或 cuda。请测试输出并说明实测耗时。')
        QApplication.clipboard().setText(common + '\n\n' + detail)
        QMessageBox.information(self, tr('复制安装提示词'), tr('已复制。发送给 Codex 或 WorkBuddy，完成后粘贴返回的 JSON。'))

    def import_tts_json(self, text):
        text = text.strip()
        if text.startswith('```') and text.endswith('```'):
            text = text.split('\n', 1)[1].rsplit('```', 1)[0].strip()
        try:
            document = json.loads(text)
            if not isinstance(document, dict):
                raise ValueError()
            entry = document if isinstance(document.get('profile'), dict) else {'profile': document}
            if any(key in entry for key in ('credentials', 'keys')):
                raise ValueError()
            if any(key in entry['profile'] for key in ('key', 'api_key', 'secret', 'token')):
                raise ValueError()
            parsed = tts_transfer.parse({'format': tts_transfer.FORMAT, 'version': 1, 'profiles': [entry]})[0]
            profile = parsed['profile']
            self.validate_tts_adapter(profile)
            self.validate_tts_endpoint(profile)
        except (ValueError, TypeError, IndexError) as error:
            raise ValueError(tr('配置格式无效，请粘贴完整的 TTS JSON，且不要包含密钥。')) from error
        self.add_tts_profile(profile['provider'], profile)
        if 'script' in parsed:
            self.tts_code_drafts[self.tts_current] = parsed['script']
            self.tts_script_source.setCurrentIndex(self.tts_script_source.findData('code'))
            self.tts_adapter_code.setPlainText(parsed['script'])

    def paste_tts_configuration(self):
        value, accepted = QInputDialog.getMultiLineText(self, tr('粘贴生成的配置'),
            tr('粘贴 Codex 或 WorkBuddy 返回的完整 JSON：'))
        if not accepted:
            return
        try:
            self.import_tts_json(value)
        except ValueError as error:
            QMessageBox.warning(self, tr('TTS 配置'), str(error))
            return
        QMessageBox.information(self, tr('TTS 配置'), tr('已添加配置，请检查路径并测试，点击确定后保存。'))

    def tts_secret_values(self):
        return {key: field.text().strip() for key, field in
                (('key', self.tts_key), ('secret', self.tts_secret), ('token', self.tts_token))
                if field.text().strip()}

    def clear_tts_credentials_on_endpoint_change(self, endpoint):
        original = self.tts_original_credentials.get(self.tts_current)
        if not original or self.tts_secret_values() != original[1]:
            return
        profile = dict(original[0], endpoint=endpoint)
        try:
            same = tts_cloud.credential_scope(profile) == tts_cloud.credential_scope(original[0])
        except ValueError:
            same = False
        if not same:
            for field in (self.tts_key, self.tts_secret, self.tts_token):
                field.clear()

    def capture_tts_profile(self):
        if self.tts_current in self.tts_profiles:
            profile = self.tts_profiles[self.tts_current]
            if self.tts_provider.currentData() == 'custom' and self.tts_script_source.currentData() == 'code':
                self.tts_code_drafts[self.tts_current] = self.tts_adapter_code.toPlainText()
            self.tts_profiles[self.tts_current] = {
                'id': self.tts_current, 'name': self.tts_name.text().strip(),
                **self.tts_values(validate=False),
                'has_credentials': profile.get('has_credentials', False),
            }
            if self.tts_provider.currentData() in TTS_WEB_PRESETS and self.tts_current not in self.tts_credential_errors:
                self.tts_credentials[self.tts_current] = self.tts_secret_values()

    def tts_profile_settings(self):
        self.capture_tts_profile()
        return {'selected_id': self.tts_current, 'profiles': list(self.tts_profiles.values())}

    def refresh_tts_profiles(self, selected):
        blocker = QSignalBlocker(self.tts_profile)
        self.tts_profile.clear()
        selected_row = 0
        for row, (ident, item) in enumerate(self.tts_profiles.items()):
            list_item = QListWidgetItem(item.get('name') or tr('语音配置'))
            list_item.setData(Qt.ItemDataRole.UserRole, ident)
            self.tts_profile.addItem(list_item)
            if ident == selected:
                selected_row = row
        self.tts_profile.setCurrentRow(selected_row if self.tts_profiles else -1)
        blocker.unblock()
        self.tts_current = None
        self.select_tts_profile()

    def select_tts_profile(self, *_):
        self.capture_tts_profile()
        item = self.tts_profile.currentItem()
        self.tts_current = item.data(Qt.ItemDataRole.UserRole) if item else None
        current = self.tts_profiles.get(self.tts_current)
        self.load_tts_settings(current or {})
        self.tts_engine.setEnabled(current is not None)
        self.tts_delete.setEnabled(current is not None)

    def add_tts_profile(self, provider, settings=None, ident=None):
        self.capture_tts_profile()
        values = {'provider': provider, **tts_cloud.defaults(provider), **(settings or {})}
        name = values.get('name') or (
            TTS_WEB_PRESETS[provider][0] if provider in TTS_WEB_PRESETS
            else tr(QWEN_LOCAL if provider == 'qwen3' else '脚本模式'))
        existing_names = {item['name'].casefold() for item in self.tts_profiles.values()}
        base_name = name
        suffix = 2
        while name.casefold() in existing_names:
            name = f'{base_name} {suffix}'
            suffix += 1
        if not ident or ident in self.tts_profiles:
            ident = uuid4().hex
        self.tts_profiles[ident] = {**values, 'id': ident, 'name': name}
        self.refresh_tts_profiles(ident)

    def rename_tts_profile(self, name):
        item = self.tts_profile.currentItem()
        if item:
            item.setText(name.strip() or tr('语音配置'))

    def delete_tts_profile(self):
        item = self.tts_profiles[self.tts_current]
        answer = QMessageBox.question(self, tr('删除配置'), tr('删除语音配置“%s”？') % item['name'])
        if answer != QMessageBox.StandardButton.Yes:
            return
        index = self.tts_profile.currentRow()
        del self.tts_profiles[self.tts_current]
        remaining = list(self.tts_profiles)
        self.refresh_tts_profiles(remaining[min(index, len(remaining) - 1)] if remaining else None)

    def change_tts_provider(self, *_):
        provider = self.tts_provider.currentData()
        if provider != self.tts_provider_loaded:
            if self.tts_provider_loaded == 'custom' and self.tts_script_source.currentData() == 'code':
                self.tts_code_drafts[self.tts_current] = self.tts_adapter_code.toPlainText()
            self.tts_credential_errors.discard(self.tts_current)
            self.tts_credentials[self.tts_current] = {}
            default_name = TTS_WEB_PRESETS[provider][0] if provider in TTS_WEB_PRESETS else tr(
                QWEN_LOCAL if provider == 'qwen3' else '脚本模式')
            name = self.tts_name.text()
            old = next((preset[0] for key, preset in TTS_WEB_PRESETS.items()
                        if key == self.tts_provider_loaded), tr(QWEN_LOCAL if self.tts_provider_loaded == 'qwen3' else '脚本模式'))
            if name == old:
                name = default_name
            self.load_tts_settings({'provider': provider, 'name': name})
            self.rename_tts_profile(name)

    def load_tts_settings(self, stored):
        provider = stored.get('provider', 'dashscope')
        self.tts_provider_loaded = provider
        with QSignalBlocker(self.tts_provider):
            self.tts_provider.setCurrentIndex(max(0, self.tts_provider.findData(provider)))
        preset = TTS_WEB_PRESETS.get(provider)
        external = preset is not None
        for button in (self.tts_copy_prompt, self.tts_paste_config, self.tts_check_paths):
            button.setVisible(not external)
        values = {**tts_cloud.defaults(provider), **stored}
        if provider == 'google' and values.get('endpoint') == 'https://texttospeech.googleapis.com/v1/text:synthesize':
            values.update(tts_cloud.defaults(provider))
        self.tts_name.setText(stored.get('name', ''))
        self.tts_device.setCurrentIndex(max(0, self.tts_device.findData(stored.get('device'))))
        self.tts_connection.setCurrentIndex(self.tts_connection.findData(
            'service' if external else 'local-script' if provider == 'custom' else 'local'))
        managed = stored.get('adapter_file')
        self.tts_script_source.setCurrentIndex(self.tts_script_source.findData('code' if managed else 'file'))
        code = self.tts_code_drafts.get(self.tts_current, '')
        if managed and self.tts_current not in self.tts_code_drafts:
            try:
                code = tts_runtime.managed_script_path(managed).read_text(encoding='utf-8')
            except (OSError, ValueError):
                code = ''
            else:
                self.tts_initial_code[self.tts_current] = code
        self.tts_adapter_code.setPlainText(code)
        for control, key in ((self.tts_address, 'endpoint'), (self.tts_voice, 'voice'), (self.tts_language, 'language'),
                             (self.tts_adapter, 'adapter')):
            value = values.get(key) or tts_cloud.defaults(provider).get(key, '')
            control.setText(value if isinstance(value, str) else '')
        python_path = values.get('python', '')
        self.tts_python.setEditText(python_path if isinstance(python_path, str) else '')
        models = preset[2] if preset else tts_cloud.LOCAL_MODELS if provider == 'qwen3' else ()
        self.tts_model.clear()
        self.tts_model.addItems(models)
        self.tts_model.setEditText(values.get('model') or (models[0] if models else ''))
        if provider == 'qwen3' and not self.tts_voice.text():
            self.tts_voice.setText('Vivian')
        parameters = stored.get('parameters', '')
        if isinstance(parameters, dict):
            parameters = json.dumps(parameters, ensure_ascii=False, indent=2) if parameters else ''
        self.tts_parameters.setPlainText(parameters if isinstance(parameters, str) else '')
        secret = self.tts_credentials.get(self.tts_current)
        if external and secret is None and stored.get('has_credentials'):
            try:
                secret = tts_cloud.credentials(values)
                self.tts_original_credentials[self.tts_current] = (values, secret)
                self.tts_credential_errors.discard(self.tts_current)
            except ValueError as error:
                self.tts_credential_errors.add(self.tts_current)
                QMessageBox.warning(self, tr('TTS 配置'), str(error))
        for key, widget in (('key', self.tts_key), ('secret', self.tts_secret), ('token', self.tts_token)):
            widget.setText((secret or {}).get(key, ''))
            widget.setEnabled(self.tts_current not in self.tts_credential_errors)
        self.tts_form.setRowVisible(self.tts_address, external)
        self.tts_form.setRowVisible(self.tts_key, external)
        self.tts_form.setRowVisible(self.tts_secret, provider == 'polly')
        self.tts_form.setRowVisible(self.tts_token, provider == 'polly')
        self.tts_key_label.setText('Access Key ID' if provider == 'polly' else 'API Key')
        self.tts_form.setRowVisible(self.tts_language, external)
        legacy_adapter = provider == 'custom' and tts_runtime.adapter_has_overrides(stored)
        self.tts_form.setRowVisible(self.tts_device, not external and (provider != 'custom' or legacy_adapter))
        self.tts_form.setRowVisible(self.tts_python, not external)
        self.update_tts_script_rows()
        self.tts_form.setRowVisible(self.tts_connection, False)
        self.tts_form.setRowVisible(self.tts_model, provider not in ('azure', 'custom') or legacy_adapter)
        self.tts_form.setRowVisible(self.tts_voice, provider != 'custom' or legacy_adapter)
        self.tts_details.setVisible(provider != 'custom' or legacy_adapter)
        if self.tts_details.isHidden():
            self.tts_details.setChecked(False)
        self.tts_model_label.setText(tr('调用模型') if external else tr('模型 ID 或本地目录'))
        url = preset[-1] if preset else 'https://github.com/QwenLM/Qwen3-TTS' if provider == 'qwen3' else ''
        self.tts_docs.setText(
            f'<a href="{url}">{tr("官方操作文档")}</a>' if url else
            '<br>'.join(tr(TTS_SCRIPT_HELP).splitlines()) + '<br>' +
            tr('粘贴的代码在点击“确定”后保存为 Anki 用户资料目录里的 Python 文件。'))
        if not external:
            self.tts_docs.setText(self.tts_docs.text() + '<br><a href="https://github.com/jrz0213/FastCardMaker/wiki/Manual-TTS-Setup">' +
                                  tr('本地 TTS 手动安装教程') + '</a>')

    def update_tts_script_rows(self):
        custom = self.tts_provider.currentData() == 'custom'
        pasted = self.tts_script_source.currentData() == 'code'
        self.tts_form.setRowVisible(self.tts_script_source, custom)
        self.tts_form.setRowVisible(self.tts_adapter_row, custom and not pasted)
        self.tts_form.setRowVisible(self.tts_adapter_code, custom and pasted)

    def tts_values(self, validate=True):
        values = {'provider': self.tts_provider.currentData(), 'connection': self.tts_connection.currentData(),
                  'endpoint': self.tts_address.text().strip(), 'model': self.tts_model.currentText().strip(),
                  'voice': self.tts_voice.text().strip(), 'device': self.tts_device.currentData(),
                  'python': self.tts_python.currentText().strip(),
                  'parameters': self.tts_parameters.toPlainText().strip()}
        if values['connection'] == 'service':
            values['language'] = self.tts_language.text().strip()
        adapter = self.tts_adapter.text().strip()
        if values['provider'] == 'custom' and self.tts_script_source.currentData() == 'code':
            values['adapter_file'] = self.tts_current + '.py'
        elif adapter and values['provider'] == 'custom':
            values['adapter'] = adapter
        if validate:
            self.validate_tts_endpoint(values)
            self.validate_tts_adapter(values)
            values['parameters'] = parse_parameters(values['parameters'])
        return values

    @staticmethod
    def validate_tts_endpoint(values):
        endpoint = values.get('endpoint')
        if endpoint and values.get('connection') == 'service':
            try:
                url = urlsplit(endpoint)
                port = url.port
                if (any(char.isspace() for char in endpoint) or url.scheme != 'https'
                        or not url.hostname or not url.path.strip('/') or url.username is not None
                        or url.query or url.fragment or port == 0):
                    raise ValueError()
            except ValueError:
                raise ValueError(tr('云端语音服务需要使用 HTTPS 接口地址。')) from None

    @staticmethod
    def validate_tts_adapter(values):
        script = values.get('adapter')
        if not script:
            return
        path = Path(script)
        if not tts_transfer.is_absolute_reference(script) or path.suffix.lower() != '.py':
            raise ValueError(tr('适配脚本需要填写本机 .py 文件的绝对路径。'))

    def choose_tts_adapter(self):
        path, _ = QFileDialog.getOpenFileName(self, tr('选择 Python 适配脚本'), self.tts_adapter.text(),
                                              tr('Python 脚本 (*.py)'))
        if path:
            self.tts_adapter.setText(path)

    def test_tts_adapter(self):
        import wave
        temporary = QTemporaryDir()
        if not temporary.isValid():
            QMessageBox.warning(self, tr('测试语音合成'), tr('无法创建音频测试的临时目录。'))
            return
        try:
            values = self.tts_values()
            if values.pop('adapter_file', None):
                code = self.tts_adapter_code.toPlainText()
                tts_runtime.validate_script_code(code)
                script = Path(temporary.path()) / 'test_adapter.py'
                tts_runtime.write_script(script, code.encode('utf-8'))
                values['adapter'] = str(script)
            external = values['connection'] == 'service'
            argv = None if external else tts_runtime.command(values)
        except ValueError as error:
            QMessageBox.warning(self, tr('测试语音合成'), str(error))
            return
        except OSError:
            QMessageBox.warning(self, tr('测试语音合成'), tr('无法保存 TTS 脚本代码。'))
            return

        dialog = QDialog(self)
        dialog.setWindowTitle(tr('测试语音合成'))
        dialog.resize(520, 280)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit('Hello from FastCard Maker.')
        text.setAccessibleName(tr('测试文字'))
        layout.addWidget(QLabel(tr('测试文字')))
        layout.addWidget(text, 1)
        status = QLabel()
        status.setWordWrap(True)
        layout.addWidget(status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        run = buttons.addButton(tr('运行测试'), QDialogButtonBox.ButtonRole.ActionRole)
        play = buttons.addButton(tr('播放音频'), QDialogButtonBox.ButtonRole.ActionRole)
        play.setEnabled(False)
        layout.addWidget(buttons)

        process = QProcess(dialog)
        process.setStandardOutputFile(QProcess.nullDevice())
        process.setStandardErrorFile(QProcess.nullDevice())
        timer = QTimer(dialog)
        timer.setSingleShot(True)
        timer.setInterval(600000)
        suffix = tts_runtime.audio_suffix(values)
        output = Path(temporary.path()) / ('test' + suffix)
        request = b''
        executor = ThreadPoolExecutor(max_workers=1) if external else None
        cancelled = Event()
        future = None
        previous_output = output
        poll = QTimer(dialog)
        poll.setInterval(60)

        def stop_playback():
            from aqt.sound import av_player
            av_player.stop_and_clear_queue_if_caller(dialog)

        def play_audio():
            from aqt.sound import av_player
            av_player.play_file_with_caller(str(previous_output), dialog)

        def show_audio():
            nonlocal previous_output
            duration = tts_runtime.validate_audio(previous_output)
            actual_suffix = tts_runtime.detect_audio_suffix(previous_output)
            if previous_output.suffix.lower() != actual_suffix:
                renamed = previous_output.with_suffix(actual_suffix)
                previous_output.rename(renamed)
                previous_output = renamed
            play.setEnabled(True)
            status.setText(tr('测试成功，可以播放音频。') if duration is None else
                           tr('测试成功，生成 %.2f 秒音频。') % duration)

        def poll_cloud():
            if not future.done():
                return
            poll.stop()
            run.setEnabled(True)
            try:
                previous_output.write_bytes(future.result())
                show_audio()
            except ValueError as error:
                status.setText(str(error))
            except (OSError, wave.Error, EOFError):
                status.setText(tr('云端语音服务未返回有效音频。'))

        play.clicked.connect(play_audio)
        poll.timeout.connect(poll_cloud)

        def start():
            nonlocal request, future, previous_output
            sentence = text.toPlainText().strip()
            if not sentence:
                return
            if play.isEnabled():
                stop_playback()
            play.setEnabled(False)
            previous_output = output.with_name(uuid4().hex + suffix)
            run.setEnabled(False)
            status.setText(tr('正在合成测试音频…'))
            if executor:
                future = executor.submit(tts_cloud.synthesize, values, sentence, cancelled.is_set,
                                         self.tts_secret_values())
                poll.start()
                return
            request = tts_runtime.request(values, sentence, previous_output)
            process.start(argv[0], argv[1:])
            if process.state() != QProcess.ProcessState.NotRunning:
                timer.start()

        def send():
            process.write(request)
            process.closeWriteChannel()

        def failed():
            if process.state() == QProcess.ProcessState.NotRunning:
                timer.stop()
                run.setEnabled(True)
                status.setText(tr('无法运行适配脚本，请检查 Python 和模型依赖。'))

        def finished(code, _exit_status):
            timer.stop()
            run.setEnabled(True)
            message = tts_runtime.adapter_error(code) if values['provider'] == 'custom' else ''
            if message:
                status.setText(message)
                return
            try:
                if code != 0:
                    raise ValueError()
                show_audio()
            except (ValueError, OSError, wave.Error, EOFError):
                status.setText(tr('TTS 未生成可读取的 %s 音频。') % suffix[1:].upper())
                return

        process.started.connect(send)
        process.errorOccurred.connect(failed)
        process.finished.connect(finished)
        timer.timeout.connect(process.kill)
        run.clicked.connect(start)
        dialog.exec()
        if play.isEnabled():
            stop_playback()
        if executor:
            cancelled.set()
            executor.shutdown(wait=False, cancel_futures=True)
        if process.state() != QProcess.ProcessState.NotRunning:
            process.kill()
            process.waitForFinished(1000)
        dialog.deleteLater()

    def show_path_report(self, title, message, issues, confirm=False):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(620, 350)
        layout = QVBoxLayout(dialog)
        summary = QLabel(message)
        summary.setTextFormat(Qt.TextFormat.PlainText)
        summary.setWordWrap(True)
        layout.addWidget(summary)
        report = QPlainTextEdit()
        report.setReadOnly(True)
        report.setPlainText(tts_transfer.describe(issues) if issues else tr('未发现无效路径。'))
        layout.addWidget(report)
        buttons = QDialogButtonBox((QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
                                   if confirm else QDialogButtonBox.StandardButton.Close)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()
        return accepted

    def check_settings_paths(self):
        issues = tts_transfer.settings_path_issues(getattr(config, 'data', {}))
        self.show_path_report(tr('检查本机路径'), tr('检查当前资料的 TTS、词典及旧版路径设置。'), issues)

    def check_tts_paths(self):
        profiles = self.tts_profile_settings()['profiles']
        issues = tts_transfer.path_issues(profiles, self.tts_code_drafts, read_scripts=True)
        self.show_path_report(tr('检查本机路径'), tr('检查当前 TTS 配置和脚本中写明的路径。'), issues)

    def _toggle_css(self, checked):
        self.css_panel.setVisible(checked)
        self.css_toggle.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)
        if checked:
            self.resize(max(self.width(), 660), max(self.height(), 650))

    def read_configuration(self):
        from ..query.background import active_job
        if active_job():
            QMessageBox.information(self, tr('读取配置'), tr('请等待当前查询任务结束后再读取配置。'))
            return
        filename, _ = QFileDialog.getOpenFileName(self, tr('导入配置'), config.media_dir,
                                                  tr('FastCard Maker 配置 (*.json *.zip)'))
        if not filename:
            return
        if Path(filename).suffix.lower() == '.zip':
            from .backup_controls import import_backup
            import_backup(self, filename)
            return
        try:
            if Path(filename).suffix.lower() != '.json':
                raise ValueError()
            from ..utils.config_storage import read_object
            settings = read_object(filename)
            from ..service import settings_transfer
            if settings.get('format') in (settings_transfer.FORMAT, tts_transfer.FORMAT) or (
                    'provider' in settings and 'connection' in settings):
                current = getattr(config, 'data', {}) or {}
                bundle = settings_transfer.parse(settings, current)
                for entry in bundle['tts']:
                    self.validate_tts_endpoint(entry['profile'])
                    self.validate_tts_adapter(entry['profile'])
                issues = settings_transfer.issues(bundle)
                message = tr('将文件中的配置导入本机。请检查路径。文件中缺少的 API 凭证会保留本机已有值。')
                if not self.show_path_report(tr('导入配置'), message, issues, confirm=True):
                    return
                settings_transfer.apply(bundle, config, current.get('backup_mode', 'manual'))
                self.finish_configuration_import()
                return
            if isinstance(settings, dict) and settings.get('format') in ('fastcm-local', 'fastcm-backup'):
                settings = settings.get('settings')
            from ..utils.config_storage import validate_settings
            validate_settings(settings, importing=True)
            message = tr('读取文件中的设置到本机？本机词典路径和 API Key 保留，媒体配置暂不覆盖。')
            issues = tts_transfer.settings_path_issues(settings, include_local_scripts=False)
            if issues:
                accepted = self.show_path_report(tr('读取配置'), message, issues, confirm=True)
            else:
                accepted = QMessageBox.question(self, tr('读取配置'), message,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes
            if not accepted:
                return
            config.import_settings(settings)
        except (OSError, ValueError, TypeError):
            QMessageBox.warning(self, tr('配置读取失败'), tr('无法读取配置文件，请检查文件格式或权限。原配置未重置。'))
            return
        self.finish_configuration_import()

    def finish_configuration_import(self):
        from ..service.ai_config import clear_session_keys
        clear_session_keys()
        self.configuration_loaded = True
        QMessageBox.information(self, tr('读取配置'),
            tr('已读取到本机。下次打开选项时，可选择是否覆盖媒体配置。'))
        self.done(QDialog.DialogCode.Rejected)

    def reset(self):
        from .backup_controls import choose_mode
        choose_mode(self, 'auto')
        self.language_combo.setCurrentIndex(0)
        self.ai_send_mode.setCurrentIndex(0)
        self.ai_rate.setValue(29)
        self.ai_timeout.setValue(600)
        self.ai_connect_timeout.setValue(DEFAULT_CONNECT_TIMEOUT)
        self.ai_retries.setValue(2)
        self.ai_markdown.setChecked(True)
        self.ai_css_enabled.setChecked(False)
        self.style_css.setPlainText(DEFAULT_CSS)
        self.auto_enabled.setChecked(False)
        self.auto_interval.setValue(5)
        for i in range(self.style_types.count()):
            self.style_types.item(i).setCheckState(Qt.CheckState.Checked)
        for i in range(self.auto_models.count()):
            self.auto_models.item(i).setCheckState(Qt.CheckState.Unchecked)
        for box in (self.check_force_update, self.check_ignore_accents, self.check_ighore_mdx_wordcase):
            box.setChecked(False)
        self.check_fuzzy_match.setChecked(False)
        self.input_thread_number.setValue(16)
        self.input_cloze_str.setText('{{c1::%s}}')
        self.input_sound_str.setText('[sound:{0}]')

    def pending_settings(self):
        selected = [self.auto_models.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.auto_models.count()) if self.auto_models.item(i).checkState() == Qt.CheckState.Checked]
        return {
            'backup_mode': self._backup_mode,
            'ui_language': self.language_combo.currentData(),
            'ai_send_mode': self.ai_send_mode.currentData(),
            'ai_markdown': self.ai_markdown.isChecked(),
            'ai_css_enabled': self.ai_css_enabled.isChecked(),
            'ai_css': self.style_css.toPlainText(),
            'ai_styles': {str(self.style_types.item(i).data(Qt.ItemDataRole.UserRole)): {'enabled': self.style_types.item(i).checkState() == Qt.CheckState.Checked} for i in range(self.style_types.count())},
            'auto_run': {'enabled': self.auto_enabled.isChecked(), 'interval_minutes': self.auto_interval.value(), 'model_ids': selected},
            'force_update': self.check_force_update.isChecked(),
            'ignore_accents': self.check_ignore_accents.isChecked(),
            'ignore_mdx_wordcase': self.check_ighore_mdx_wordcase.isChecked(),
            'fuzzy_match': self.check_fuzzy_match.isChecked(),
            'thread_number': self.input_thread_number.value(),
            'cloze_str': self.input_cloze_str.text(), 'sound_str': self.input_sound_str.text()}

    def save_tts(self):
        tts = self.tts_profile_settings()
        names = set()
        scripts = []
        for index, profile in enumerate(tts['profiles']):
            field = self.tts_address
            try:
                name = profile['name'].casefold()
                if not name or name in names:
                    field = self.tts_name
                    raise ValueError(tr('请为每份语音配置填写不同的名称。'))
                names.add(name)
                self.validate_tts_endpoint(profile)
                field = self.tts_adapter
                self.validate_tts_adapter(profile)
                if profile.get('adapter_file') and profile['id'] in self.tts_code_drafts:
                    field = self.tts_adapter_code
                    code = self.tts_code_drafts[profile['id']]
                    tts_runtime.validate_script_code(code)
                    if code != self.tts_initial_code.get(profile['id']):
                        scripts.append((tts_runtime.managed_script_path(profile['adapter_file']), code.encode('utf-8')))
                field = self.tts_parameters
                parameters = parse_parameters(profile.get('parameters', {}))
                secrets = self.tts_credentials.get(profile['id'], {})
                if profile['provider'] == 'polly' and secrets.get('key') and not secrets.get('secret'):
                    field = self.tts_secret
                    raise ValueError(tr('Amazon Polly 需要 Access Key ID 和 Secret Access Key。'))
            except ValueError as error:
                self.settings_tabs.setCurrentIndex(self.tts_tab)
                self.tts_profile.setCurrentRow(index)
                if field is self.tts_parameters:
                    self.tts_details.setChecked(True)
                field.setFocus()
                QMessageBox.warning(self, tr('语音合成'), str(error))
                return False
            tts['profiles'][index] = dict(profile, parameters=parameters)
        originals = {item['id']: item for item in getattr(config, 'data', {}).get('tts_settings', {}).get('profiles', [])
                     if isinstance(item, dict) and item.get('id')}
        changes = []
        written = []
        scripts_written = []
        failed_writing_script = False
        try:
            for profile in tts['profiles']:
                ident = profile['id']
                previous = originals.pop(ident, {})
                secrets = self.tts_credentials.get(ident)
                if secrets is not None and profile['connection'] == 'service':
                    before, old_secrets = self.tts_original_credentials.get(ident, ({}, {}))
                    if secrets != old_secrets or secrets and profile['endpoint'] != before.get('endpoint'):
                        changes.append((profile, secrets, previous))
                    profile['has_credentials'] = bool(secrets.get('key'))
                elif previous.get('has_credentials') and profile['connection'] in ('local', 'local-script'):
                    changes.append((previous, {}, previous))
                    profile['has_credentials'] = False
            for deleted in originals.values():
                if deleted.get('has_credentials'):
                    changes.append((deleted, {}, deleted))
            for profile, secrets, previous in changes:
                original = tts_cloud.credentials(previous) if previous.get('has_credentials') else {}
                tts_cloud.save_credentials(profile, secrets)
                written.append((previous or profile, original))
            failed_writing_script = True
            for path, code in scripts:
                original = path.read_bytes() if path.exists() else None
                if original != code:
                    tts_runtime.write_script(path, code)
                    scripts_written.append((path, original))
            failed_writing_script = False
            config.update({'tts_settings': tts})
        except (OSError, ValueError) as exc:
            from ..utils.logger import logger
            for path, original in reversed(scripts_written):
                try:
                    if original is None:
                        path.unlink(missing_ok=True)
                    else:
                        tts_runtime.write_script(path, original)
                except OSError:
                    logger.error('Could not restore a managed TTS script')
            for profile, original in reversed(written):
                try:
                    tts_cloud.save_credentials(profile, original)
                except OSError:
                    logger.error('Could not restore a TTS vault entry')
            detail = (str(exc) if isinstance(exc, ValueError) else
                      tr('无法保存 TTS 脚本代码。' if failed_writing_script else '无法保存 TTS 配置。'))
            QMessageBox.warning(self, tr('TTS 配置'), detail)
            return False

    def save(self):
        if self.tts_only:
            return self.save_tts()
        if self.ai_css_enabled.isChecked():
            try:
                rules(self.style_css.toPlainText())
            except ValueError as error:
                QMessageBox.warning(self, tr('AI 内容格式'), str(error))
                return False
        try:
            config.update({'backup_mode': self._backup_mode})
            save_transport(self.ai_rate.value(), self.ai_timeout.value(), self.ai_connect_timeout.value(), self.ai_retries.value())
        except ValueError as error:
            QMessageBox.warning(self, tr('AI 设置'), str(error))
            return False
        config.update(self.pending_settings())

    def accept(self):
        if self.tts_only:
            if self.save() is not False:
                super().accept()
            return
        previous = getattr(config, 'ui_language', '')
        if self.save() is False:
            return
        if previous != self.language_combo.currentData():
            from ..service.refresh import get_updater
            get_updater().request()
        super().accept()
