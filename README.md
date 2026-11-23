# 挂刀助手 steam-guadao

把现金折价换成 Steam 钱包余额的半自动工具：程序负责查行情、算比例、生成购物清单、核对库存、提醒和记账；下单、收货、上架、手机确认这些涉及账号的操作由你来做，程序会给出提示并等你完成。

**安全边界**：程序只读取公开行情和你公开的 Steam 库存，**从不索取密码、令牌文件（maFile）、API Key 或平台 Cookie**，也不会替你下单、上架或确认。

需要 Python 3.10+，只用标准库，不用安装任何依赖。

## 快速开始

**双击项目根目录里的 `挂刀助手.app`。** 会弹出一个独立窗口（Chrome 的应用窗口，没有地址栏），左侧有五个页面：

| 页面 | 做什么 |
|---|---|
| 总览 | 当前批次进度、保护期倒计时、累计花费和省下的钱、市场比例走势 |
| 当前批次 | 一步一步的向导，每一步标明“自动”或“需要你操作”，附带按钮和说明 |
| 行情 | 扫描当前比例好的饰品，可以勾选后直接开新批次 |
| 账本 | 所有批次和明细，一键导出 CSV |
| 准备与设置 | 首次准备清单、Steam 个人资料链接、选饰品条件、比例到价提醒 |

- 页面里的 Steam / BUFF / 悠悠链接会在你**平时用的浏览器**里打开，因为你在那里登录了 Steam、装了 Steam Economy Enhancer。
- 关掉窗口约 3 分钟后，后台自动退出；窗口最小化或被挡住不影响。进度都保存在 `data/ledger.db`。
- 第一次打开如果 macOS 提示“无法验证开发者”，在访达里右键 App → 打开。
- 可以把 App 拖到程序坞。**移动项目文件夹后**，需要重新生成 App：`bash scripts/build_mac_app.sh`。
- 没有 Chrome 时会用默认浏览器打开；也可以在终端运行 `python3 -m guadao` 打开图形界面。

## 一批的完整流程

| 步骤 | 谁来做 | 程序做什么 |
|---|---|---|
| 1 定目标余额 | 你 | 输入目标金额，自动加 8% 余量 |
| 2 选饰品 | **自动** | 从 SkinPan 取 BUFF 高流动性候选 → 用 Steam 人民币实时价复核（取最低挂单价和 24h 成交中位价中较低的一个）→ 按比例、成交量、价格区间筛选 → 生成分散到 3–5 种饰品的清单，件数不超过 Steam 日成交量的 1/4 |
| 3 下单 | 你 | 逐个打开 BUFF 商品页（附悠悠有品比价链接），记录实际件数和单价 |
| 4 收货 | 你 + 自动核对 | 提示你在 Steam 接受报价；对比下单前后的公开库存，自动确认收到几件 |
| 5 保护期 | **自动** | 计算可出售时间，生成日历提醒（.ics），到期发系统通知 |
| 6 上架 | 你 + 自动定价 | 拉 Steam 实时价给出建议挂单价和预期到手；打开库存页，你用 Steam Economy Enhancer 批量上架 |
| 7 手机确认 | 你 | 提示核对后全部确认 |
| 8 记录成交 | 你 + 自动推算 | 根据库存推算卖出件数，按 Steam 手续费规则算出到手金额和实际比例，导出账本 |

## 命令行（备用）

图形界面和命令行共用同一套业务逻辑（`guadao/flow.py`）和同一个账本。

```bash
python3 -m guadao init                 # 首次准备
python3 -m guadao batch                # 开始一批，或从断点继续；随时输入 q 退出
python3 -m guadao scan                 # 只看行情
python3 -m guadao status               # 各批次进度、保护期倒计时
python3 -m guadao report               # 累计统计 + 历次扫描的市场比例 + 导出账本
python3 -m guadao export               # 导出 CSV 账本
python3 -m guadao links                # 常用链接
python3 -m guadao watch --below 0.78   # 定时任务用：比例到价发系统通知
python3 -m guadao batch --engine hangdao   # 用开源 steam-hangdao-calc 选饰品（更保守）
```

## 账本

- 程序自动记录到 `data/ledger.db`，`report` / `export` 导出到 `data/exports/`：
  - `ledger.csv`：每批每种饰品一行，含计划价、实际买入价、收货时间、可出售时间、挂单价、到手额、实际比例
  - `batches.csv`：每批一行的汇总
- 不用程序也可以手动记：复制 `templates/ledger_template.csv`，用 Excel 或 Numbers 打开。

## 整合的开源项目

| 项目 | 用在哪 | 方式 |
|---|---|---|
| [Steam Economy Enhancer](https://github.com/Nuklon/Steam-Economy-Enhancer)（MIT） | 第 6 步批量上架 | 浏览器油猴脚本，[一键安装](https://raw.githubusercontent.com/Nuklon/Steam-Economy-Enhancer/master/code.user.js) |
| [steam-hangdao-calc](https://github.com/skysskkyy/steam-hangdao-calc)（MIT） | 第 2 步可选引擎 | `vendor/` 子模块，`--engine hangdao` 调用其行情与推荐模块；不调用它的 BUFF 登录和读取 Chrome Cookie 功能 |
| [cs2-marketplace-ids](https://github.com/ModestSerhat/cs2-marketplace-ids) | 直接打开 BUFF / 悠悠商品页 | 公开数据，缓存 7 天 |
| [SkinPan](https://skinpan.com/zh/steam-balance) | 第 2 步候选来源 | 公开接口 |

刻意没有整合的：Steamauto 自动收货、steamguard-cli / ASF 自动确认、任何需要令牌文件或 Cookie 的工具。原因见 [挂刀充值手册](https://claude.ai/artifact/Tj6vMYVCqtGfqgNrJTN3dY)。

## 定时提醒（可选）

比例到价时发通知，例如每 2 小时扫描一次：

```bash
crontab -e
# 加入一行（路径按你的实际情况修改）：
0 */2 * * * cd ~/Projects/steam-guadao && /usr/bin/python3 -m guadao watch --below 0.78 >> data/watch.log 2>&1
```

## 已知限制

- SkinPan 的第三方价格是美元换算的，和 BUFF 实时价会有偏差；下单时以平台显示的价格为准，程序会按你输入的实际价格重新计算比例。
- Steam 价格接口每分钟只允许约 20 次请求，复核 25 件大约需要 1.5 分钟；被限流时会自动等待。
- 公开库存接口看不到挂单状态：挂单中的饰品也会从库存里消失，所以卖出件数只是推算，以 Steam“我的市场历史”为准。
- 交易保护期按收货时间加 7 天估算；库存里所有新饰品都被标记为可出售时，程序会提示你可以提前上架。

## 测试

```bash
python3 -m unittest discover tests
```
