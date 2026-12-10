# Audio Converter

macOS 本地音频转换工具，Apple Silicon 原生运行，最低 macOS 14。

支持 QQ 音乐、网易云 NCM 与普通音频混合批量导入；分次导入会追加，重复文件自动去重。
输出 MP3（最高 320 kbps）、FLAC、WAV、原始编码及双输出；尽可能保留标签和封面。
音频不上传。新版 QQ musicex 沿用原项目官方授权取密钥流程，需要本机下载账号有效登录及网络。

这是私人仓库。安装包仅通过本仓库的私人 Release 提供，不启用公开下载或 GitHub Pages。

## 安装与构建

从私人 Releases 下载 Audio-Converter-4.1.3-arm64.dmg，拖入 Applications。
应用使用 ad-hoc 签名，未公证；不要求关闭系统安全机制。
源码构建：在 macos/ 执行 `bash app/build.sh --arch arm64`。

## 验证

115 项后端测试通过，继承分次导入队列修复；改名后打包后端的四种来源混合批次 4 首成功、0 失败。
APP 严格签名及 DMG 校验通过。更名未改动 QQ 和 NCM 转换算法。

## 许可

基于原 TuneFree_Mac 项目，保留其 MIT 许可。NCM 实现适配自 MengYX 的 Unlock Music 项目。
第三方许可见 Licenses/；后端仍保留原内部模块名称以避免破坏转换兼容性。
