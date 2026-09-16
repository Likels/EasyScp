# Android Mirror

Android Mirror 是一个基于官方 [scrcpy](https://github.com/Genymobile/scrcpy) 的桌面投屏与控制工具，支持通过 USB 或 Wi-Fi 连接 Android 设备，并提供多屏浏览、截图、录屏和常用按键控制。

项目使用 Python 3 和 Tkinter 编写。打包后的可执行文件自带 Python 运行时；首次使用时，程序还会自动下载并安装当前平台对应的官方 scrcpy / ADB 便携组件。

## 已支持平台

| 平台 | 运行方式 | 打包产物 |
| --- | --- | --- |
| Windows 10/11 x64 | `AndroidMirror.exe` | zip 便携包 / Inno Setup 安装器 |
| macOS（x86_64 / arm64） | `AndroidMirror.app` | DMG 安装镜像 |
| Linux x86_64 | `AndroidMirror` | tar.gz 便携包 |

当前官方 scrcpy 只发布 Windows x64/x86、macOS x86_64/arm64 和 Linux x86_64 的预编译包。其他架构或发行版需要自行在系统 PATH 中安装 `scrcpy` 和 `adb`。

## 使用

1. 手机打开「开发者选项」和「USB 调试」。
2. 启动程序。
3. 首次运行点击「安装投屏组件」，程序会下载当前平台的官方 scrcpy 便携包。
4. 用 USB 连接手机，并在手机上允许当前电脑进行 USB 调试。
5. 选择设备并点击「开始投屏」。
6. 选择设备后点击「截图」，可将 Android 画面保存为 PNG；不打开投屏窗口也可以截图。
7. 点击「开始录屏」选择 MP4 保存位置，再点击「停止录屏」结束并传回文件。Android 系统自带的 `screenrecord` 单次最长只能录 180 秒，到时设备会自行停止，程序会把已录制的内容保存下来；需要更长的视频请分段录制后自行拼接。

如需无线连接，请让手机和电脑处于同一局域网：先通过 USB 选中设备，点击「USB 转无线」；连接成功后即可拔掉数据线。Android 11 及以上也可在系统「无线调试」页面完成配对后，直接在地址框中连接设备地址。

## 本地构建

### Windows

```powershell
powershell -ExecutionPolicy Bypass -File .\packaging\build_windows.ps1
```

脚本会：

1. 检查并安装 PyInstaller；
2. 下载并打包当前平台的 scrcpy / ADB；
3. 生成 `dist\AndroidMirror.exe`；
4. 生成 `release\AndroidMirror-windows-x86_64-*.zip`；
5. 如果本机安装了 Inno Setup，还会生成 `.exe` 安装器。

### macOS

```bash
bash packaging/build_macos.sh
```

脚本会生成 `dist/AndroidMirror.app` 和 `release/AndroidMirror-macos-<arch>-*.dmg`。

### Linux

```bash
bash packaging/build_linux.sh
```

脚本会生成 `dist/AndroidMirror` 和 `release/AndroidMirror-linux-<arch>-*.tar.gz`。

所有平台都可以用下面的命令单独准备当前平台的 scrcpy 组件：

```bash
python scripts/prepare_scrcpy.py --force
```

## 测试

```bash
python -m unittest discover -s tests -v
```

## 许可说明

本项目遵循其开源许可；scrcpy、ADB 及其附带组件分别遵循 Genymobile 和 Android 开源项目的许可。仓库不会修改或重新分发这些二进制文件，而是在构建或首次运行时从官方 GitHub Release 下载。
