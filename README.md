# FastCard Maker

[中文教程](https://github.com/jrz0213/FastCardMaker/wiki/Chinese-Guide) · [English guide](https://github.com/jrz0213/FastCardMaker/wiki/English-Guide) · [日本語ガイド](https://github.com/jrz0213/FastCardMaker/wiki/Japanese-Guide) · [AnkiWeb](https://ankiweb.net/shared/info/962326418)

FastCard Maker 可以把学习材料整理成 Anki 问答笔记，也可以用 AI、词典和语音合成补充已有笔记。

FastCard Maker is an Anki add-on for filling note fields with AI, dictionaries, and text-to-speech, and for creating notes in batches.

FastCard Maker は教材から Anki の一問一答ノートを作成し、AI・辞書・音声合成で既存のノートも補えます。

## 主要功能 / Features

- **AI 制卡**　选择 API、Claude Code CLI 或 Codex CLI。输入材料，选择主题讲解或问答，预览后按显示顺序添加笔记。
- **词典查询**　按字段选择本地词典或网络来源，也可用 AI 辅助编写解析脚本。
- **语音合成**　用 `{{sound:例句}}` 朗读字段，或用 `{{sound:"Good morning"}}` 朗读固定文字。音频保存到 Anki 媒体目录。[本地 TTS 快速安装](https://github.com/jrz0213/FastCardMaker/wiki/Quick-TTS-Setup)

**New in the CLI update** · Select Claude Code CLI or Codex CLI under **AI settings**. Use an installed, signed-in CLI for field filling, batch notes and dictionary scripts. Selected content goes to that service and uses its quota.

**新機能**　「AI 設定」で Claude Code CLI または Codex CLI を選択できます。選んだ内容は各サービスに送信され、ログイン中のアカウントの利用枠を消費します。

## 安装 / Installation

在 Anki 中选择「工具 → 附加组件 → 获取插件」，输入 **962326418**，安装后重启 Anki。
In Anki, choose **Tools → Add-ons → Get Add-ons**, enter **962326418**, and restart Anki.

Anki の「ツール → アドオン → アドオンを入手」で **962326418** を入力し、Anki を再起動します。

使用 CLI 时，先在本机安装并登录对应工具。所选内容会发送给对应服务并使用其额度。详见 [Wiki](https://github.com/jrz0213/FastCardMaker/wiki)。

## 来源与许可 / Credits and license

本项目基于 [FastWordQuery](https://github.com/sth2018/FastWordQuery) 和 [WordQuery](https://github.com/finalion/WordQuery) 开发，遵循 [GPL-3.0](LICENSE) 许可证。

This project builds on FastWordQuery and WordQuery and is distributed under GPL-3.0.
