# USTC Paper Hub（GitHub 云端打包安装包版）

面向中国科学技术大学师生的**本地论文聚合检索、校内权限下载与 AI（MCP）操控桌面软件**。

## 上传 GitHub 直接出免配置安装包（推荐，本机无需装 Python）

1. 在 GitHub 新建一个仓库，把本文件夹里的全部文件（包含 `.github/` 目录）上传或推送上去。
2. 打开仓库顶部的 **Actions → Build Windows Installer (Setup.exe)**（推送后会自动触发，也可手动点 **Run workflow**）。
3. 等待几分钟编译完成后，在页面底部的 **Artifacts** 直接下载：
   - **`USTC-Paper-Hub-Setup.exe`**：Windows 图形化安装程序（已内置 Python 运行时、全部依赖和 Playwright Chromium 浏览器内核，双击下一步安装即用，自动建桌面快捷方式）。
   - **`USTC-Paper-Hub-Portable-Win64.zip`**：绿色免安装便携版，解压双击 `USTC-Paper-Hub.exe` 即可运行。

## 启动后怎么用

- 点右上角 **「中科大校内登录」** 完成一次 [idp.ustc.edu.cn](https://idp.ustc.edu.cn/) 本人认证，即可自动适配 IEEE / ACM / Nature / Elsevier / 知网下载；
- 点右上角 **「AI 接入 (MCP)」** 一键复制配置，粘贴到 Claude Desktop / Cursor 即可让 AI 直接搜论文、下论文和读论文；
- 点右上角 **「设置」** 填写你的邮箱（用于 Unpaywall OA 获取）与单日下载上限。
