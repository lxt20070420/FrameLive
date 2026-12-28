# FrameLive

FrameLive 是本地视频识别面板。Windows 版支持窗口和采集卡，Apple 芯片版支持画面识别。模型保存在 `models/`。

## 在另一台 Windows 电脑上安装

安装 Python 3.12 x64、Git for Windows 和 GitHub CLI。使用有权访问此私有仓库的账号，在新终端执行下面的命令，登录时按浏览器提示授权。

```powershell
gh auth login --hostname github.com --git-protocol https --web
gh repo clone lxt20070420/FrameLive
Set-Location FrameLive
.\start.bat
```

首次启动会自动创建本机虚拟环境并安装基础包。若缺少 Windows 运行库，请安装 [Microsoft Visual C++ x64](https://aka.ms/vc14/vc_redist.x64.exe)。请保留克隆生成的隐藏目录 `.git`。下载 ZIP 的副本不能直接拉取或推送。

## 更新与环境

停止识别，打开面板顶部的「更新与环境」。各电脑独立保存两个自动同步开关，首次克隆后请按需勾选。

- **检查更新** 获取远端版本和提交差异，不改变工作区。
- **拉取更新** 只允许 main 分支快进。拉取后点击「重启面板」。存在本地改动或分支分叉时请先在 Git 中处理，程序不会强制覆盖。
- **上传变更** 核对清单后提交同步范围内的新增、修改和删除，并推送本地待发提交。网络失败时已提交的内容会保留，恢复联网后重试。
- **启动时自动拉取** 在双击 `start.bat` 后、加载面板前执行。依赖清单变化时自动安装。离线时继续使用本地版本。
- **退出时自动上传** 正常退出后在后台执行，只自动提交已跟踪文件的修改。新增或删除文件需手动上传。已有暂存内容时暂停。关机前请等待上传结束，日志见 `.framelive/maintenance.log`。

同步范围包括 Python 源码、ONNX 权重、启动脚本、依赖清单和项目说明。设备与个人配置、GPU 兼容记录、编译缓存、打包产物及虚拟环境留在本机。不会同步 Codex 对话。切换电脑前请确认上一台已成功推送，避免两边同时改同一文件。

## 依赖与硬件

「检测环境」检查 Python 包和设备状态。可选的 TensorRT 需要兼容的 NVIDIA 显卡。安装依赖时面板先退出以释放正在使用的 DLL，成功后自动重启。

驱动通过 Windows 更新或厂商提供的签名 INF 包安装。安装本地驱动需允许系统提权，仅对匹配的设备生效。程序不会从仓库自动执行驱动安装包。换电脑后请重新选择采集卡和串口。

更多说明见 [Windows 使用说明](README.txt) 和 [Mac 使用说明](Mac使用说明.txt)。模型来源与使用限制见 Windows 使用说明。
