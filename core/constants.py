"""模块级常量：仓库地址、分页阈值、缓存参数、帮助文本。

单独成文件是为了让 handlers/ 下的分组模块能直接 import，避免与 main.py 循环依赖。
"""

from pathlib import Path

from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

PLUGIN_NAME = "astrbot_plugin_arknights"
PLUGIN_VERSION = "1.1.42"

# 插件仓库（自建定制版）。国内直连 GitHub 常常超时，所以网页访问走 gh-proxy
# 镜像节点，源码包直链走 ghfast（该节点只代理 raw/archive，不代理仓库网页）。
REPO_SLUG = "wyy-creater0687/astrbot_plugin_arknights"
REPO_URL = f"https://github.com/{REPO_SLUG}"
REPO_MIRROR = f"https://gh-proxy.com/{REPO_URL}"
REPO_ZIP = f"https://ghfast.top/{REPO_URL}/archive/refs/heads/main.zip"

# 卫戍排名缓存的 schema 版本。v2 起每条记录多存角色头像；v3 起把「叠层最高
# 一局」换成「每一局终极模拟的盟约明细」（games），供单盟约排行榜逐局排名；
# v4 起再存最近连胜（streak）与最近一把的时间戳（last_game），供连胜榜使用；
# v5 起连胜只算终极模拟（ABYSS），旧缓存里的 streak 是全部难度混算的，必须重采。
# v8 起逐局盟约保留零层盟约（调和/独行/协防干员等），绝技按精锐干员数写入等级 1/2，
# 旧缓存里这些盟约被 layer<=0 过滤掉了，必须重采。
# v9 起每条记录多存 strategy_stats（各策略胜场 / 总场次，含失败局），供策略榜按
# Wilson 得分下限排名；旧缓存没有这个字段，必须重采补齐。
# 卫戍战绩分页：30 局以内一张长图（模板 30 行仍在截图上限内），
# 超过 30 局每 20 局一张图；支持合并转发的适配器再包成一条聊天记录。
GARRISON_SINGLE_PAGE_LIMIT = 30
GARRISON_PAGE_SIZE = 20

RANK_CACHE_VERSION = 9

# 连胜 / 连败榜的 streak / loss_streak 口径自 v5 起固定为多人终极；后续缓存
# 版本升级（如 v9 给策略榜新增 strategy_stats）不代表旧 streak 失效，连胜/连败
# 榜按这个最低版本过滤，旧行照常上榜。策略榜只读带 strategy_stats 的行，不受影响。
STREAK_CACHE_VERSION = 5

# 主盟约叠层榜默认展示前 10 名；`ark<盟约>排行榜 20` 可以放宽，上限防止出图爆炸。
BOND_RANK_DEFAULT = 10
BOND_RANK_MAX = 50
# 盟约榜的缓存有效期。原来跟奖杯榜共用 6 小时缓存，用户刚打完一局高层数要等
# 很久才上榜，会以为自己的成绩根本没被统计到；这里单独压到 15 分钟。
BOND_RANK_CACHE_TTL = 15 * 60

# How often the health watchdog probes the self-hosted service, and how many
# consecutive bad observations it takes to raise an alert. The service writes
# `last_error` on the very first failed refresh but only flips `stale` after
# `stale_minutes`, so watching `last_error` catches a dead credential far sooner;
# requiring several consecutive hits rides out a transient network blip.
HEALTH_WATCH_MINUTES = 5
HEALTH_WATCH_FAILURES = 3

# Seconds the QR code stays valid, and how often it is polled.
QR_TIMEOUT = 120
QR_POLL_INTERVAL = 2

QR_PROMPT = """请使用「森空岛」APP 扫描二维码完成登录

1. 打开森空岛 APP
2. 点击右上角「+」→「扫一扫」
3. 扫描下方二维码并确认登录

二维码 2 分钟内有效；登录成功、超时或被拒后会自动撤回。"""

# Appended to the QR prompt when binding is started in a group chat.
GROUP_QR_WARNING = (
    "\n\n群聊中扫码请注意：二维码等同于登录凭证，不要转发给他人。\n"
    "谁先扫码，TA 的森空岛账号就会绑定到发起指令的这个人名下。"
)

BIND_HINT_GROUP = "群里请 @迷迭香 发送 `/ark绑定` 即可，不用再私信。"
BIND_HINT_PRIVATE = "私信直接发送 `/ark绑定` 即可。"

NO_BINDING_TEXT = (
    "你还没有绑定账号。群里请 @迷迭香 发送 `/ark绑定`，"
    "私信直接发送 `/ark绑定` 扫码登录即可。"
)

WELCOME_TEXT = (
    "欢迎使用罗德岛终端。\n"
    "直接扫描下方二维码绑定森空岛。\n"
    "以后重绑：私信直接发送 `/ark绑定` 即可。\n"
    "每天发送 `/ark签到` 即可签到，发送 `/ark订阅签到` 可开启群内签到通知。"
)

# Sūyóu (QQ official) uses openids; the bind plugin keeps the openid -> QQ map.
SUYOU_ROSTER_DB = Path(
    r"C:\Users\wuxim\data\plugin_data\suyou_bind\persons.db"
)

# Substrings that indicate the stored passport token is no longer usable.
# Do not include a bare HTTP 403 here: Skland also uses 403 for permission and
# rate-limit responses, and deleting the binding on those would be destructive.
AUTH_ERROR_MARKERS = ("未登录", "登录失效", "凭证失效", "失效", "过期", "unauthorized", "401")

# 森空岛限流时网关可能直接回 405 / 429，或者给出「请求过多」这类文案。这类失败
# 退避重试一下通常就过，不该让用户以为插件坏了，更不该清掉绑定。
RATE_LIMIT_MARKERS = (
    "405",
    "429",
    "请求过多",
    "请求频繁",
    "风控",
    "限流",
    "too many requests",
    "rate limit",
)

# How many source images to forward when a card cannot be rendered; the rest are
# reachable through `ark公告 <编号>`.
_MAX_FALLBACK_IMAGES = 6

# Every command is namespaced with ark so that it can never collide with the
# Endfield plugin (which registers bare 理智 / 便签 / 签到 / 扫码绑定 ... and a
# permissive "xx面板" regex). Keep this prefix on every command.
CMD_PREFIX = "ark"

HELP_TEXT = """罗德岛终端 · 明日方舟助手

所有指令以 `/ark` 开头，避免与终末地插件（zmd）的同名指令冲突。

【账号绑定】
/ark绑定              使用森空岛 APP 扫码登录（唯一登录方式）；群里 @迷迭香 /ark绑定，私信直接 /ark绑定
/ark绑定列表          查看所有绑定账号
/ark切换绑定 <序号>    切换主账号
/ark删除绑定 <序号>    解绑指定账号

【数据查询】
/ark便签              账号总览
/ark理智              理智与回满时间
/ark干员列表          已持有干员图鉴
/ark干员 <干员名>      单个干员详情

【DPS 查询】
/arkdps <干员>        DPS / 总伤 / 榜单排名（出图）
/arkdps <干员> <技能> 指定技能序号或技能名片段，如 /arkdps 能天使 3

【日常玩法】
/ark基建              基建设施与干员心情
/ark剿灭              剿灭作战与本周合成玉
/ark肉鸽              集成战略收藏品与投资
/ark任务              每日/每周任务与周常奖励
/ark公招              公开招募栏位状态

【卫戍协议】
/ark卫戍战绩 [局数]   默认 15 局；数字前空格可省；30 局以内一张长图，超过每 20 局一张
/ark卫戍成功          卫戍协议最近 15 局成功战绩（出图）
/ark卫戍便签          卫戍协议统计便签（出图）
/ark卫戍总排名        所有绑定角色的卫戍奖杯排行（出图）
/ark卫戍群排名        本群成员的卫戍奖杯排行（出图）
/连胜榜              卫戍协议连胜榜：@机器人说「连胜榜」即可，只算多人终极，赢一把 +1，断一把归零
/连败榜              卫戍协议连败榜：@机器人说「连败榜」即可，只算多人终极，输一把 +1，赢一把归零
/胜率榜              卫戍协议胜率榜：联合模拟（多人）完整生涯，至少 10 局才上榜
/策略榜              卫戍协议策略榜：多人终极最近 100 局，按 Wilson 下限（z = 1.96）排名，胜场 w / 总场次 n
/二重奏策略榜        单个策略的完整角色榜（如 二重奏策略榜）：也认干员名/俗称，大丑/森蚺=暴躁铁皮、铃兰=御守之力、苏苏洛=强制休整、复奏=二重奏、机械师=精巧设计
/ark<盟约>排行榜 [数量]  单个盟约的榜单（叠层/绝技等级；调和、独行等无数字盟约也能查）；「炎榜 / 炎排行榜」默认前 10，「炎榜 20 / 炎排行榜 20 / 炎排行 20」看前 20 名（带「榜/排行/排行榜」+ 纯阿拉伯数字 = 榜单条数），结尾加「刷新」强制重采（出图）
@机器人 <盟约> [盟约/榜] <名次>  查全榜第 N 名的单局战绩（仅前 50 名内在榜，且仅统计模拟成功的通关局，失败局不上榜），不用 @ 人：不带榜写「炎 1 / 炎 第一 / 炎 一 / 炎 第5名 / 炎盟约 1」，或带榜用名次写法「炎榜 第一 / 炎榜 第5名 / 炎榜 5名」；「炎榜 1 / 炎榜 20」是前 N 名榜单，不是单局
@机器人 <盟约> [盟约/榜] <角色名或QQ号> [名次]  按角色名/QQ号查 TA **在前 50 名内在榜的局**里的个人第 N 局（不写名次默认第 1；如 炎榜 挽月、炎 挽月、炎盟约 挽月 第二、炎榜 2902413293）；TA 个人最高若掉出前 50 不展示；也可继续用 @某人 炎 第一 的写法
@机器人 @某人 <盟约>[盟约/榜] [名次]  或 @机器人 <盟约>榜@某人  按 @ 的人查 TA 前 50 名内在榜的局：不写名次默认榜内第 1 局；写名次先核对 TA 是否全榜第 N 名，不在则按 TA 榜内第 N 局（如 @雨璇 莱塔尼亚、莱塔尼亚榜@挽月、@雨璇 莱塔尼亚 第十六）
@某人 <盟约>[盟约/榜] [名次]  （不 @ 机器人）全量群消息下可直接 @对方 后说「炎榜」「炎榜 第一」查 TA 的在榜战绩；QQ 官方「@机器人」事件会丢掉消息里 @ 的其他人，所以真 @ 对方时不要同时 @机器人

【官方公告】
/ark公告              公告列表（`ark公告 <编号>` 看正文）
/ark订阅公告 / ark取消订阅公告  新公告推送到当前会话

【抽卡】
/ark当期抽卡记录      当期卡池抽卡记录（出图）
/ark抽卡分析          抽卡统计与出货分析（出图；加“同步”强制刷新）

【签到与提醒】
/ark签到              森空岛签到（明日方舟 + 终末地·测试）
/ark订阅理智 / ark取消订阅理智  理智回满推送
/ark订阅签到 / ark取消订阅签到  群内签到结果通知

【下载与彩蛋】
/arkmaa              MAA 最新稳定版 Windows x64 镜像下载
/ark海嗣             随机发送海嗣动图
/ark区               赛博锁区表情包（两张一起发）
/ark插件仓库         罗德岛终端 GitHub 仓库（附国内镜像节点）

账号凭证仅保存在本机，且不会在任何回复中回显。

本插件纯公益，禁止售卖。遇到收费代装、收费代挂的一律不是本人，别付钱。

群聊发送指令请以 `/` 开头，例如 `/ark便签`；不用 @ 机器人。
"""

# Structured copy of HELP_TEXT used by the rendered help card.
HELP_SECTIONS = [
    {
        "title": "下载与彩蛋",
        "items": [
            {"cmd": "/arkmaa", "desc": "MAA 最新稳定版 Windows x64 镜像下载"},
            {"cmd": "/ark海嗣", "desc": "随机发送海嗣动图"},
            {"cmd": "/ark区", "desc": "赛博锁区表情包（两张一起发）"},
            {"cmd": "/ark插件仓库", "desc": "罗德岛终端 GitHub 仓库（附国内镜像节点）"},
        ],
    },
    {
        "title": "账号绑定",
        "items": [
            {"cmd": "/ark绑定", "desc": "森空岛 APP 扫码登录（唯一登录方式）；群里请 @迷迭香 发送 /ark绑定，私信直接发送 /ark绑定（不用 @）"},
            {"cmd": "/ark绑定列表", "desc": "查看所有绑定账号"},
            {"cmd": "/ark切换绑定 <序号>", "desc": "切换主账号"},
            {"cmd": "/ark删除绑定 <序号>", "desc": "解绑指定账号"},
        ],
    },
    {
        "title": "数据查询",
        "items": [
            {"cmd": "/ark便签", "desc": "账号总览"},
            {"cmd": "/ark理智", "desc": "理智与回满时间"},
            {"cmd": "/ark干员列表", "desc": "已持有干员图鉴"},
            {"cmd": "/ark干员 <干员名>", "desc": "单个干员详情"},
        ],
    },
    {
        "title": "DPS 查询",
        "items": [
            {"cmd": "/arkdps <干员>", "desc": "DPS / 总伤 / 榜单排名（出图）"},
            {
                "cmd": "/arkdps <干员> <技能>",
                "desc": "指定技能序号或技能名片段，如 /arkdps 能天使 3",
            },
        ],
    },
    {
        "title": "日常玩法",
        "items": [
            {"cmd": "/ark基建", "desc": "基建设施与干员心情"},
            {"cmd": "/ark剿灭", "desc": "剿灭作战与本周合成玉"},
            {"cmd": "/ark肉鸽", "desc": "集成战略收藏品与投资"},
            {"cmd": "/ark任务", "desc": "每日/每周任务与周常奖励"},
            {"cmd": "/ark公招", "desc": "公开招募栏位状态"},
        ],
    },
    {
        "title": "卫戍协议",
        "items": [
            {"cmd": "/ark卫戍战绩 [局数]", "desc": "默认 15 局；数字前空格可省；30 局以内一张长图；超过 30 局每 20 局一张（可合并转发时合成一条聊天记录）"},
            {"cmd": "/ark卫戍成功", "desc": "卫戍协议最近 15 局成功战绩（出图）"},
            {"cmd": "/ark卫戍便签", "desc": "卫戍协议统计便签（出图）"},
            {"cmd": "/ark卫戍总排名", "desc": "所有绑定角色的卫戍奖杯排行（出图，每次实时刷新）"},
            {"cmd": "/ark卫戍群排名", "desc": "本群成员的卫戍奖杯排行（出图）"},
            {"cmd": "/连胜榜", "desc": "卫戍协议连胜榜，发 /连胜榜（或 @机器人 说）即可；只算多人终极（联合模拟·终极难度），赢一把 +1，断一把归零（出图）"},
            {"cmd": "/连败榜", "desc": "卫戍协议连败榜，发 /连败榜（或 @机器人 说）即可；只算多人终极（联合模拟·终极难度），输一把 +1，赢一把归零（出图）"},
            {"cmd": "/胜率榜", "desc": "卫戍协议胜率榜，联合模拟（多人）完整生涯；胜率 = 胜场 ÷ 场次，至少 10 局才上榜（出图）"},
            {"cmd": "/策略榜", "desc": "卫戍协议策略榜，按各策略的 Wilson 得分下限排名（z = 1.96）；只算多人终极（联合模拟·终极难度）最近 100 局，失败局也计入总场次（出图）"},
            {"cmd": "/二重奏策略榜", "desc": "单个策略的完整角色榜（如 二重奏策略榜）：支持干员名 / 俗称，大丑·森蚺=暴躁铁皮、铃兰=御守之力、苏苏洛=强制休整、复奏=二重奏、机械师=精巧设计 等；只算多人终极最近 100 局，按每个角色在该策略上的 Wilson 下限排名（出图）"},
            {
                "cmd": "/ark<盟约>排行榜 [数量]",
                "desc": "单个盟约的榜单（叠层 / 绝技等级；调和、独行、协防干员等无数字盟约也能查；只统计多人终极通关局，模拟失败不上榜）：「炎榜 / 炎排行榜」默认前 10；「炎榜 20 / 炎排行榜 20 / 炎排行 20」看前 20（带「榜/排行/排行榜」+ 纯阿拉伯数字 = 榜单条数）；结尾加「刷新」强制重采（出图）",
            },
            {
                "cmd": "@机器人 <盟约> [盟约/榜] <名次>",
                "desc": "不用 @ 人：查全榜第 N 名的单局卫戍战绩卡（1 / 一 / 第一 / 第一名 / 第1名都行；仅展示盟约榜前 50 名内在榜的局）。不带榜：炎 1、炎 第一、炎 一、炎 第5名、炎盟约 1；带榜请用明确名次写法：炎榜 第一、炎榜 第5名、炎榜 5名。注意「炎榜 1 / 炎榜 20」是前 N 名榜单，不是单局。只算多人终极，实时 100 局与历史归档一起排名，归档局标「归档」",
            },
            {
                "cmd": "@机器人 <盟约> [盟约/榜] <角色名或QQ号> [名次]",
                "desc": "不用 @ 人：按森空岛角色名或 QQ 号查 TA 在盟约榜前 50 名内「在榜的局」里的第 N 局（不写名次默认第 1，如 炎榜 挽月、炎 挽月、炎盟约 挽月 第二、炎榜 2902413293）；个人最高若掉出前 50 不展示；也兼容 @某人 炎 第一 的写法，此时先核对 TA 是否全榜第 N 名，不在则按 TA 榜内第 N 局",
            },
            {
                "cmd": "@机器人 @某人 <盟约>[盟约/榜] [名次] / @机器人 <盟约>榜@某人",
                "desc": "按 @ 的人查 TA 在前 50 名内在榜的局：不写名次默认榜内第 1 局；写名次先核对 TA 是否全榜第 N 名，不在则按 TA 榜内第 N 局；个人最高若掉出前 50 不展示。@ 放在盟约/榜后面也行（如 莱塔尼亚榜@挽月、@雨璇 莱塔尼亚、@雨璇 莱塔尼亚 第十六）；只显示角色名与游戏 UID，不显示 QQ 号/平台 ID",
            },
            {
                "cmd": "@某人 <盟约>[盟约/榜] [名次]（不 @ 机器人）",
                "desc": "如果机器人开启了全量群消息：可直接 @对方 然后说 炎榜 / 炎榜 第一 / 伊比利亚榜 雨璇 查 TA 的在榜战绩，不用 @机器人（QQ 官方 @机器人 的事件会丢掉消息里 @ 的其他人；全量群消息的 @ 才会带过来）。若群里没开全量消息，还是用文字名字：炎榜 挽月",
            },
        ],
    },
    {
        "title": "官方公告",
        "items": [
            {"cmd": "/ark公告", "desc": "公告列表，可带编号看正文"},
            {"cmd": "/ark订阅公告 / ark取消订阅公告", "desc": "新公告推送到当前会话"},
        ],
    },
    {
        "title": "抽卡",
        "items": [
            {"cmd": "/ark当期抽卡记录", "desc": "当期卡池的抽卡记录（出图）"},
            {
                "cmd": "/ark抽卡分析",
                "desc": "抽卡统计与出货分析（出图；加“同步”强制刷新）",
            },
        ],
    },
    {
        "title": "签到与提醒",
        "items": [
            {"cmd": "/ark签到", "desc": "森空岛签到（明日方舟 + 终末地·测试）"},
            {"cmd": "/ark订阅理智 / ark取消订阅理智", "desc": "理智回满推送到当前会话"},
            {"cmd": "/ark订阅签到 / ark取消订阅签到", "desc": "群内签到结果通知"},
        ],
    },
    {
        "title": "米游社签到（已兼容）",
        "items": [
            {"cmd": "/mys绑定", "desc": "私聊机器人发送，扫码登录米游社（群里不出二维码）"},
        ],
    },
]
