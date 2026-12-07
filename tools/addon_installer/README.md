# 附加包的一键安装

这个文件夹里是打附加包压缩包时一起放进去的东西（`tools/make_public.py --addons`）：

| 文件 | 作用 |
| --- | --- |
| `安装.cmd` | 双击安装。只有 ASCII 字符，真正的事情交给 `addon-setup.ps1`。 |
| `卸载.cmd` | 双击卸载。 |
| `addon-setup.ps1` | 安装和卸载的全部逻辑和提示语。用 Windows 自带的 PowerShell 5.1，不需要 Python。带 BOM 的 UTF-8。 |
| `先看这里.txt` | 给下载的人看的说明。`{title}`、`{version}`、`{id}`、`{needs}` 在打包时填上。 |

压缩包解压出来是这样：

```
ATI-addon-<id>-<版本>/
  先看这里.txt
  安装.cmd
  卸载.cmd
  addon-setup.ps1
  <id>/            ← 附加包本身（addon.toml 在这里面）
```

安装做的事：把 `<id>/` 复制到 `<数据文件夹>\addons\<id>`（已经有就换掉）。
数据文件夹的找法和程序一样：设置了环境变量 `ATI_HOME` 就用它，否则是「文档\Augustine」。
卸载做的事：删掉 `<数据文件夹>\addons\<id>`。别的都不碰。

自动测试在 `tests/test_addon_installer.py`（只用临时文件夹）。
