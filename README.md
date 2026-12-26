# xdoj-cli

适用于西安电子科技大学 XDOJ（`xdoj-ssm`）的本地命令行做题工作流工具：在编辑器终端内一站式完成 **登录 → 查练习/题单 → 拉题与解析样例 → 本地编译测试（支持函数题自动拼 `main.cpp`）→ 提交 → 实时查看总结果与各测试点详情**，告别在编辑器和网页之间反复切换。

## 特性

- **全流程闭环**：`xdoj go <题号>` 一键完成本地编译测样例、提交代码与实时轮询评测结果。
- **双题型完整支持**：
  - **完整程序（`solutionType=0`）**：本地编译单个 `.cpp`，提交时自动上传源文件。
  - **函数题/程序片段（`solutionType=1`）**：自动下载官方 `main.cpp` 主程序并在本地自动拼接编译测试，提交时仅发送你的函数代码片段。
- **按练习自动分文件夹**：题目代码自动归类到 `<工作区>/<练习标题>/<题号>.cpp`（例如 `练习5-函数/219.cpp`），已有代码绝不覆盖；PDF 题面、样例、主程序和编译产物统一收敛在根目录 `.xdoj/` 下。无论在工作区根目录还是任意练习子目录内运行命令都能自动识别。
- **贴合 OJ 的本地比对**：默认遵循题目自带的 4 项 XDOJ 输出比对标志，提前提醒可能的「格式错误（PE）」，同时提供 `--relaxed` 和 `--strict` 模式。
- **无感会话续登**：默认将凭证保存在 `~/.config/xdoj/session.json`（Windows 为 `C:\Users\<用户名>\.config\xdoj\session.json`，Unix 权限 `0600`），遇 Tomcat 会话超时（302）自动静默重登并恢复当前练习上下文；同时支持 `--no-save-password` 与 `--cookie <JSESSIONID>` 复用浏览器会话。

## 环境要求

- 支持 **Windows / macOS / Linux**
- Python 3.11+（推荐使用 [uv](https://docs.astral.sh/uv/)）
- 本地 C++ 编译器（如 Windows MinGW `g++`、macOS `clang++`/`g++`、Linux `g++`，支持 `-std=c++17`，并已加入 `PATH`）

## 安装

如果本机尚未安装 `uv`，先安装 `uv`：

- **Windows（PowerShell）**：
  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```
- **macOS / Linux**：
  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```

安装 `xdoj-cli`（Windows / macOS / Linux 通用）：

```bash
uv tool install git+https://github.com/20110021/xdoj-cli.git
```

或拉取源码以可编辑模式安装：

```bash
git clone https://github.com/20110021/xdoj-cli.git
cd xdoj-cli
uv tool install --editable .
```

> **Windows / 终端常见提示**：
> - 安装后如果终端提示找不到 `xdoj` 命令，运行 `uv tool update-shell` 并**重新打开终端**即可生效。
> - 如果 `xdoj test` 提示找不到 `g++`（例如只安装了 Dev-C++ / Code::Blocks / MinGW 但未配置环境变量），可以将对应 `MinGW\bin` 目录加入系统 `PATH`，或临时通过 `--compiler "C:\path\to\g++.exe"` 指定编译器路径（也可在会话配置文件的 `compiler` 字段中持久化）。

## 快速上手

```bash
# 1. 登录一次即可长期有效（凭证保存在 ~/.config/xdoj/session.json，过期自动续登；再次运行 `xdoj login` 会自动复用本地凭证，换号加 `--switch`）
xdoj login

# 如果不想在本地保存密码，可改用：
# xdoj login --no-save-password
# 或直接复用浏览器中的 JSESSIONID：
# xdoj login --cookie <JSESSIONID>
# 如需切换账号或重新输入密码：
# xdoj login --switch

# 2. 查看练习列表并切换当前练习
xdoj contests
xdoj use <练习编号>
xdoj list

# 3. 拉取题目（下载 PDF、提取样例、函数题自动下 main.cpp，并在 `<练习标题>/<题号>.cpp` 顶部以注释写入题面内容，已有代码绝不覆盖）
xdoj pull <题号>
# 拉取当前练习全部未 AC 题（如需用含题面注释的新模板强制覆盖已有空文件，可加 --force / -f）：
xdoj pull --all
xdoj pull --all --force

# 如果工作区根目录有旧版本平铺的 <题号>.cpp，可一键按练习归类到对应子文件夹：
xdoj organize --dry-run   # 先预览
xdoj organize             # 确认移动（绝不覆盖目标同名文件）

# 查看已提取的题面文本 / 使用系统默认阅读器打开原版 PDF（支持 --all 批量查看/打开）
xdoj show <题号>
xdoj show --all
xdoj open <题号>
xdoj open --all

# 4. 本地编译并运行样例测试
xdoj test <题号>
# 宽松比对（忽略行首/行尾空格、连续空白与空行）/ 严格逐字节比对：
xdoj test <题号> --relaxed
xdoj test <题号> --strict

# 5. 一键测样例 → 全过自动提交 → 实时看评测结果和各测试点详情
xdoj go <题号>
# 如需跳过本地测试直接提交（go 和 submit 均支持）：
xdoj go <题号> --no-test

# 6. 查看提交历史与单次提交详情
xdoj status [题号]
xdoj status --detail <提交号>

# 7. 清除本地保存的会话与凭证
xdoj logout
```

> 提示：若个别题目 PDF 排版特殊导致未自动解析出样例，可在 `.xdoj/problems/<题号>/samples/` 下手动创建 `1.in` / `1.out`（重新 `pull` 时若解析为空不会覆盖你手动添加的样例）。

## 开发与测试

所有单元测试完全离线运行（使用内置合成夹具，无需联网）：

```bash
uv sync
uv run pytest -v
```

## 注意事项与免责声明

- 本工具仅用于**个人日常编程练习的本地效率提升**，不包含任何解题、代写或绕过限制功能。
- 请遵守所在学校的课程与考试规定，**严禁在闭卷/受限机考环境中使用，亦请勿用于高频刷接口**。
- 使用本工具产生的一切提交记录与后果由使用者自行承担。

## License

[MIT](./LICENSE)
