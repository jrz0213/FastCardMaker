"""Automatic backup choices and manual transfer of global settings."""
from pathlib import Path
from aqt.qt import *
from ..context import config
from ..translations import text as tr
from .help_widgets import with_help


def build_controls(dialog, layout):
    group = QGroupBox(tr('配置保存'))
    box = QVBoxLayout(group)
    dialog.backup_mode = QToolButton()
    dialog.backup_mode.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    menu = QMenu(dialog.backup_mode)
    actions = QActionGroup(menu)
    actions.setExclusive(True)
    dialog.backup_modes = {}
    mode = getattr(config, 'data', {}).get('backup_mode', 'manual')
    for code, label in (('auto', tr('自动备份')), ('manual', tr('不参与自动备份'))):
        action = menu.addAction(label)
        action.setCheckable(True)
        actions.addAction(action)
        action.setChecked(mode == code)
        dialog.backup_modes[code] = action
        action.triggered.connect(lambda checked, value=code: choose_mode(dialog, value))
    dialog.backup_mode.setMenu(menu)
    box.addWidget(with_help(dialog.backup_mode, tr('配置保存'), tr(
        '自动备份会同步 AI 配置和当前词典脚本。选择“不参与自动备份”后，这两项可通过导入和导出手动传递。普通设置和字段配置沿用媒体配置。\n\n'
        'TTS 配置、API 凭证和手动导出的文件不参与自动备份。导出使用已保存的配置。')))
    notice = QLabel(tr('TTS 配置和 API 凭证不参与自动备份。'))
    notice.setWordWrap(True)
    box.addWidget(notice)
    dialog.backup_manual = QWidget()
    buttons = QHBoxLayout(dialog.backup_manual)
    buttons.setContentsMargins(0, 0, 0, 0)
    dialog.import_backup_button = QPushButton(tr('导入配置'))
    dialog.export_backup_button = QPushButton(tr('导出配置'))
    dialog.export_backup_button.setToolTip(tr('导出已保存的配置；当前页面未保存的修改不会包含在内。'))
    dialog.import_backup_button.clicked.connect(dialog.read_configuration)
    dialog.export_backup_button.clicked.connect(lambda: export_backup(dialog))
    buttons.addWidget(dialog.import_backup_button)
    buttons.addWidget(dialog.export_backup_button)
    box.addWidget(dialog.backup_manual)
    layout.addWidget(group)
    choose_mode(dialog, mode)


def choose_mode(dialog, mode):
    mode = mode if mode in ('auto', 'manual') else 'manual'
    dialog._backup_mode = mode
    dialog.backup_modes[mode].setChecked(True)
    dialog.backup_mode.setText(tr('不参与自动备份' if mode == 'manual' else '自动备份'))


def export_backup(dialog):
    from ..service.script_library import snapshot, script_directory
    from ..service.ai_support.store import read_settings
    from ..service.settings_transfer import build
    from ..utils.config_storage import atomic_write

    options = QDialog(dialog)
    options.setWindowTitle(tr('导出配置'))
    layout = QVBoxLayout(options)
    keys = QCheckBox(tr('包含 API 凭证'))
    scripts = QCheckBox(tr('包含本地 Python 脚本'))
    notice = QLabel(tr('API 凭证会明文写入导出文件，请妥善保管。脚本也可能包含自己写入的密钥。'))
    notice.setWordWrap(True)
    for widget in (keys, scripts, notice):
        layout.addWidget(widget)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(options.accept)
    buttons.rejected.connect(options.reject)
    layout.addWidget(buttons)
    accepted = options.exec() == QDialog.DialogCode.Accepted
    include_keys, include_scripts = keys.isChecked(), scripts.isChecked()
    options.deleteLater()
    if not accepted:
        return
    path, _ = QFileDialog.getSaveFileName(dialog, tr('导出配置'), str(Path.home() / 'FastCardMaker.json'),
                                         tr('FastCard Maker 配置 (*.json)'))
    if not path:
        return
    try:
        if Path(path).suffix.lower() != '.json':
            path += '.json'
        bundle = build(config.data or {}, read_settings(include_keys=include_keys),
                       snapshot(script_directory()) if include_scripts else {}, include_keys, include_scripts)
        atomic_write(path, bundle)
        dialog.show_path_report(tr('导出配置'), tr('配置已导出。文件内记录了导出时发现的路径问题。'),
                                bundle['path_checks'])
    except (OSError, ValueError, SyntaxError, UnicodeError):
        QMessageBox.warning(dialog, tr('导出配置'), tr('无法导出插件配置，请检查文件、脚本和系统凭证库。'))


def import_backup(dialog, path=None):
    from ..utils.backup_store import read_bundle
    from ..service.settings_transfer import apply
    if path is None:
        path, _ = QFileDialog.getOpenFileName(dialog, tr('导入 ZIP'), config.media_dir, '*.zip')
    if not path:
        return
    try:
        if Path(path).suffix.lower() != '.zip':
            raise ValueError('Expected a ZIP backup')
        bundle = read_bundle(path)
        if bundle is None:
            raise ValueError('Backup not found')
        from ..service.tts_transfer import settings_path_issues
        message = tr('用备份中的配置和脚本更新本机？当前页面未保存的修改将放弃，导入后关闭此页。缺失的 API Key 不会清空本机密钥。')
        scripts = [(name, item['source']) for name, item in bundle['scripts'].items()]
        issues = settings_path_issues(bundle['settings'], scripts, include_local_scripts=False)
        if issues:
            accepted = dialog.show_path_report(tr('导入 ZIP'), message, issues, confirm=True)
        else:
            accepted = QMessageBox.question(dialog, tr('导入 ZIP'), message,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes
        if not accepted:
            return
        from ..service.ai_support.migration import scrub, _profiles
        cleaned = scrub(bundle['settings'], _profiles(getattr(config, 'data', {})))
        if cleaned != bundle['settings']:
            from ..utils.backup_store import write_bundle
            write_bundle(path, settings=cleaned)
            bundle['settings'] = cleaned
        # Import does not switch the device's selected backup mode.
        incoming = dict(bundle['settings'], backup_mode=dialog._backup_mode)
        from ..utils.config_storage import validate_settings
        validate_settings(incoming, importing=True)
        apply({'settings': incoming, 'paths': {}, 'tts': [], 'scripts': bundle['scripts'], 'ai_keys': {}},
              config, getattr(config, 'data', {}).get('backup_mode', 'manual'))
        dialog.finish_configuration_import()
    except (OSError, ValueError, SyntaxError) as error:
        QMessageBox.warning(dialog, tr('导入 ZIP'), str(error))
