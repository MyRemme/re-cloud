# re-cloud · 风生云起

**Blender 5.2 体积云插件 · v1.4.0**　|　Windows x64 · NVIDIA CUDA

从 42 种云形或自己的模型开始造型，用高度曲线调整云底和云顶，用风场让云团飘移、翻滚和消散。烘焙完成后，Blender 可以直接播放 OpenVDB 序列。

[下载安装包](https://github.com/MyRemme/re-cloud/releases/download/v1.4.0/re-cloud-1.4.0.zip)　·　[观看 6 秒演示](Studio14/Aurelia_Wind.mp4)　·　[动画与风场指南](风生云起%201.4%20使用指南.md)　·　[造型与光照手册](使用说明.md)

![暮色流云](docs/Ribbon.png)

## 安装

本次更新统一了项目名、插件名和侧栏名称。版本保持 1.4.0，旧工程与预设可以继续使用。

1. 下载 [re-cloud-1.4.0.zip](re-cloud-1.4.0.zip)，保留 ZIP 格式。
2. 打开 Blender 的「编辑 → 偏好设置 → 插件」，从右上角菜单选择「从磁盘安装」。
3. 启用 **re-cloud · 风生云起**。在物体模式的 3D 视图中按 `N`，打开 **re-cloud** 侧栏。
4. 点击「新建体积云」，在艺术配方中选「盛夏积云」，然后在「动态云与 VDB 序列」中点击「动态预览」。

插件内含预编译 PTX，使用第一块 CUDA 设备。为兼容旧工程与已有配方，Python 模块沿用 `aurelia_clouds`，本地配方和缓存目录仍为 `AureliaClouds`。从旧版升级后请重启 Blender。

## 从源码体验示例

下载并解压完整仓库，或用 Git 克隆到本机。双击以下启动脚本，首次运行会在本地生成示例和相应的 VDB。也可以用环境变量 `BLENDER_EXE` 指定 Blender 5.2 的可执行文件。

| 启动脚本 | 示例 |
| --- | --- |
| [Open_Wind_Studio.cmd](Open_Wind_Studio.cmd) | 48 帧盛夏积云循环动画 |
| [Open_Cloud_Studio.cmd](Open_Cloud_Studio.cmd) | 静态造型与材质预览 |

| 盛夏积云 | 天空之塔 |
| --- | --- |
| ![盛夏积云](docs/Summer.png) | ![天空之塔](docs/Tower.png) |

## 创作工具

- **造型**　控制球、模型转云、五种布尔组合、六层噪声和局部影响器。
- **动画**　分层风场、五条可编辑高度曲线、六种动画配方、循环、取消和断点续烘。
- **光照**　预烘焙、混合、物理散射三种模式，支持太阳灯跟随与密度缓存复用。
- **云海**　沿曲线、闭合区域或地表分布，按图层控制。每层共享最多八组体积网格。

播放草稿自动使用 64 或 80 档，暂停后逐步细化。建议先用 96 档试烘一小段，确定运动效果后再升至 192 或 256 档。详见 [RTX 4060 Laptop 性能对照](tests/v14/performance.md)。

## 构建与测试

普通打包只需要 Python。修改 `cumulus.cu` 时，请在 `CUDA_NVRTC_DIR` 或 `CUDA_PATH\bin` 提供 NVRTC 及其 builtins DLL，再运行 `python tools/compile_ptx.py`。第三方编译器和体积缓存不随仓库分发。

在仓库根目录使用 PowerShell 运行以下命令。示例生成脚本会写入 `Studio14`，建议在干净的工作副本中执行。

```powershell
python tests/package.py
$B = $env:BLENDER_EXE
& $B -b --factory-startup --disable-autoexec --python-exit-code 1 --python tests/v14/verify_zip.py
& $B -b --factory-startup --disable-autoexec --python-exit-code 1 --python tests/v14/verify_features.py
& $B -b --factory-startup --disable-autoexec --python-exit-code 1 --python tests/v14/verify_animation.py
& $B -b --factory-startup --disable-autoexec --python-exit-code 1 --python tests/v14/showcases.py
& $B -b --factory-startup --disable-autoexec --python-exit-code 1 --python tests/v14/playback.py
```
