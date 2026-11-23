# 挂刀助手 steam-guadao

把现金折价换成 Steam 钱包余额的半自动工具：程序负责查行情、算比例、生成购物清单、核对库存、提醒和记账；下单、收货、上架、手机确认这些涉及账号的操作由你来做，程序会给出提示并等你完成。

**安全边界**：程序只读取公开行情和你公开的 Steam 库存，**从不索取密码、令牌文件（maFile）、API Key 或平台 Cookie**，也不会替你下单、上架或确认。

需要 Python 3.10+，只用标准库，不用安装任何依赖。

## 快速开始

第一次使用先安装 App（之后每次更新代码也重新运行一次）：

```bash
bash scripts/build_mac_app.sh
```

它会编译一个**原生 Mac App** 并安装到“应用程序”文件夹（/Applications 可写时装到那里，否则装到 ~/Applications）。之后可以从启动台、访达的“应用程序”或 Spotlight 打开 **挂刀助手**。窗口是系统自带的 WebKit 窗口，程序坞里有它自己的图标；在图标上右键 → 选项 → **在程序坞中保留**，以后一键打开。左侧有六个页面：

| 页面 | 做什么 |
|---|---|
| 总览 | 当前批次进度、保护期倒计时、累计花费和省下的钱、市场比例走势 |
| 当前批次 | 一步一步的向导，每一步标明“自动”或“需要你操作”，附带按钮和说明 |
| 行情 | 挂刀指数走势图（7 天 / 30 天 / 90 天 / 全部）；扫描当前比例好的饰品，可以勾选后直接开新批次，或者拉黑 |
| 愿望单 | 国区现价、**史低**、**价格曲线**、在线人数、评测；目标价 / 史低 / 打折提醒；**Steam 大促日历**和“什么时候开始倒余额”的建议；按现价或按大促预估（史低）一键开一批；记录已购买游戏折算成现金实际花了多少 |
| 账本 | 所有批次和明细，一键导出带公式的 Excel 和 CSV |
| 准备与设置 | 首次准备清单、Steam 个人资料链接、选饰品条件、比例到价提醒、饰品黑名单 |

- 页面里的 Steam / BUFF / 悠悠链接会在你**平时用的浏览器**里打开，因为你在那里登录了 Steam、装了 Steam Economy Enhancer。
- 关闭窗口或按 ⌘Q 即退出，后台服务一起结束。进度都保存在 `data/ledger.db`。
- App 只是一个外壳，代码仍然在项目文件夹里运行。**移动项目文件夹后**，重新运行一次 `bash scripts/build_mac_app.sh`。
- 编译原生 App 需要 Xcode 或命令行工具里的 `swiftc`（`xcode-select --install`）。没有时脚本会自动退回旧方式：用 Chrome 独立窗口打开，这种方式下程序坞里没有单独的图标，关掉窗口约 3 分钟后后台退出。
- 第一次打开如果 macOS 提示“无法验证开发者”，在访达里右键 App → 打开。
- 也可以在终端运行 `python3 -m guadao` 打开图形界面（Chrome 窗口方式）。
- 原生外壳的源码是 `scripts/macos/GuadaoApp.swift`。

## 一批的完整流程

| 步骤 | 谁来做 | 程序做什么 |
|---|---|---|
| 1 定目标余额 | 你 | 输入目标金额，自动加 8% 余量 |
| 2 选饰品 | **自动** | 从 SkinPan 取 BUFF 高流动性候选（跳过黑名单）→ 用 Steam 人民币实时价复核（取最低挂单价和 24h 成交中位价中较低的一个）→ 按比例、成交量、价格区间筛选 → 生成分散到 3–5 种饰品的清单，件数不超过 Steam 日成交量的 1/4 → 单价换成 BUFF 实时在售最低价并重算比例 |
| 3 下单 | 你 | 逐个打开 BUFF 商品页（附悠悠有品比价链接），可随时刷新 BUFF 实时价，记录实际件数和单价 |
| 4 收货 | 你 + 自动核对 | 提示你在 Steam 接受报价；对比下单前后的公开库存，自动确认收到几件 |
| 5 保护期 | **自动** | 计算可出售时间，生成日历提醒（.ics），到期发系统通知 |
| 6 上架 | 你 + 自动定价 | 拉 Steam 实时价给出建议挂单价和预期到手；打开库存页，你用 Steam Economy Enhancer 批量上架 |
| 7 手机确认 | 你 | 提示核对后全部确认 |
| 8 记录成交 | 你 + 自动监控 | **挂单监控**每 30 分钟检查一次：挂单是否被压价、饰品是否回到库存，有变化发通知，可以直接改挂单价；你对照市场历史填写成交，程序按 Steam 手续费规则算出到手金额和实际比例，导出账本。表现不好的饰品会建议加入黑名单 |

## 命令行（备用）

图形界面和命令行共用同一套业务逻辑（`guadao/flow.py`）和同一个账本。

```bash
python3 -m guadao init                 # 首次准备
python3 -m guadao batch                # 开始一批，或从断点继续；随时输入 q 退出
python3 -m guadao scan                 # 只看行情
python3 -m guadao status               # 各批次进度、保护期倒计时
python3 -m guadao report               # 累计统计 + 历次扫描的市场比例 + 导出账本
python3 -m guadao export               # 导出 Excel（带公式）和 CSV 账本
python3 -m guadao links                # 常用链接
python3 -m guadao watch --below 0.78   # 定时任务用：比例到价发系统通知
python3 -m guadao batch --engine hangdao   # 用开源 steam-hangdao-calc 选饰品（更保守）
```

## 账本

- 程序自动记录到 `data/ledger.db`，每批完成时和点“导出”时写到 `data/exports/`：
  - `账本.xlsx`：三张表。“明细”里的买入总额、实际比例、相当于省下都是公式；“批次”用 SUMIF 汇总明细；“汇总”统计所有已完成批次。改了明细里的数字，其他表会自动重算
  - `ledger.csv`：每批每种饰品一行，含计划价、实际买入价、收货时间、可出售时间、挂单价、成交单价、到手额、实际比例
  - `batches.csv`：每批一行的汇总
- 不用程序也可以手动记：复制 `templates/ledger_template.csv`，用 Excel 或 Numbers 打开。

## 整合的开源项目

| 项目 | 用在哪 | 方式 |
|---|---|---|
| [Steam Economy Enhancer](https://github.com/Nuklon/Steam-Economy-Enhancer)（MIT） | 第 6 步批量上架 | 浏览器油猴脚本，[一键安装](https://raw.githubusercontent.com/Nuklon/Steam-Economy-Enhancer/master/code.user.js) |
| [steam-hangdao-calc](https://github.com/skysskkyy/steam-hangdao-calc)（MIT） | 第 2 步可选引擎 | `vendor/` 子模块，`--engine hangdao` 调用其行情与推荐模块；不调用它的 BUFF 登录和读取 Chrome Cookie 功能 |
| [cs2-marketplace-ids](https://github.com/ModestSerhat/cs2-marketplace-ids) | 直接打开 BUFF / 悠悠商品页 | 公开数据，缓存 7 天 |
| [SkinPan](https://skinpan.com/zh/steam-balance) | 第 2 步候选来源 | 公开接口 |
| BUFF 商品信息接口 | 第 2、3 步实时价 | BUFF 网页自己用的公开接口，不带登录信息，每 2.5 秒最多一次 |
| Steam 商店接口 | 愿望单 | 商店搜索、国区价格、公开愿望单（IWishlistService）、在线人数（GetNumberOfCurrentPlayers）、评测 |
| [IsThereAnyDeal API](https://github.com/IsThereAnyDeal/API) | 愿望单史低、价格曲线 | 可选。需要免费注册的 API Key，在“准备与设置”里填写；Key 只存在本机、只放在请求头里发给 api.isthereanydeal.com，界面上只显示末 4 位 |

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
- **程序无法判断你的挂单是否已经卖出。** Steam 的成交记录只有登录后才能看到，而饰品上架、下架都会换新的 asset id，公开数据追踪不到。挂单监控只报告公开数据能确定的事：是否被压价、是否回到库存、市场最近的成交量。成交件数请对照“我的市场历史”填写。
- 愿望单导入需要 Steam 隐私设置里“游戏详情”为公开；每次最多导入 60 个，超出的再点一次即可。
- 史低和价格曲线来自 IsThereAnyDeal（Steam 国区，2026-11 实测可用）；没有 Key 时只显示程序自己每天记录的价格，曲线从添加游戏那天开始积累。
- 好评率接口（appreviews）在部分网络下会跳回 Steam 首页，这时只显示评测总数。
- 大促日历内置 Valve 已公布的 2026 冬促、2027 春促和夏促日期；之后的活动需要自己添加。“最晚开始倒余额”= 大促开始 − 交易保护期 − 2 天准备。
- 价格快照和史低每天更新一次、在线人数每小时记一次，都只在 App 开着时进行。

## 愿望单是怎么工作的

| 功能 | 数据 | 频率 |
|---|---|---|
| 现价、折扣 | Steam 商店 | App 开着时每天自动记一次；点“刷新价格和史低”时立即更新 |
| 史低、价格曲线 | IsThereAnyDeal（Steam 国区） | 每天一次，缓存 1 天 |
| 打折提醒 | 现价快照 | 同一次折扣只提醒一次，恢复原价后重置 |
| 目标价 / 史低提醒 | 现价 + 史低 | 每次价格更新后检查，到价提醒一次，价格回升后重置 |
| 在线人数 | Steam 公开接口 | 每小时一次，详情页画 30 天曲线 |
| 倒余额建议 | 大促日历 + 交易保护期 + 挂刀指数 + 愿望单缺口 | 打开总览或愿望单时计算 |
| 已购买 | 你填写的支付价和当时的挂刀比例 | 折算现金 = 支付 × 比例，默认用最近一批的实际比例 |
- 交易保护期按收货时间加 7 天估算；库存里所有新饰品都被标记为可出售时，程序会提示你可以提前上架。

## 测试

```bash
python3 -m unittest discover tests
```
