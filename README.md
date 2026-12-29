# 群通知（astrbot_plugin_send_group）

AstrBot 插件 ｜ v2.3.2

面向**管理员**的群消息通知工具：一键向所有群或指定群推送文字 / 多图（按原顺序混合）/ 视频 / 语音 / 合并转发，支持黑名单 / 白名单、并发、重试、群名显示、发送统计、随机后缀（可配置）。

> **⚠ 只能走 OneBot v11 接口**：本插件调用的是 OneBot v11 的 `get_group_list` 和 `send_group_msg` 两个接口（aiocqhttp 适配器 / SnowLuma 等 OneBot v11 实现）。
> **QQ 官方 Bot 适配器用不了**（官方 Bot 没有这两个接口）。
>
> **必须配合「检测全部群」插件 `astrbot_plugin_group_query`** 一起装（同一发布包内），先用它确认机器人加入的全部群。
>
> <sub>只测试过 SnowLuma 框架，其他框架未知。</sub>

---

## 安装

1. 把 `astrbot_plugin_group_query` 和 `astrbot_plugin_send_group` 两个目录放进 AstrBot 的 `data/plugins/` 下
2. 重启 AstrBot（或在插件管理里重载）
3. 先在群里发一次 `查询全部群聊`（管理员），确认能拿到群列表（说明接口走的是 OneBot v11）
4. 再发 `通知 测试` 试试

---

## 指令（管理员）

### 发送

| 指令 | 说明 |
|---|---|
| `通知 <消息> [+多图]` | 推送到所有群（文字+多图按顺序混合，支持视频/语音/合并转发） |
| `发送群 <群号...> <消息>` | 推送到指定群，可多个群号 |
| `通知预览 [关键词:xxx]` | 预览将会发送的群列表 |
| `确认发送` / `取消发送` | 预览确认（`confirm_before_send` 开启时） |
| `停止发送` | 取消当前发送任务 |

### 名单

| 指令 | 说明 |
|---|---|
| `屏蔽群 <群号...>` / `解除屏蔽群 <群号...>` | 管理黑名单 |
| `查看屏蔽列表` | 查看黑名单 |
| `白名单模式` / `黑名单模式` | 切换名单模式 |
| `添加白名单 <群号...>` / `移除白名单 <群号...>` / `查看白名单` | 管理白名单 |

### 设置 / 统计

| 指令 | 说明 |
|---|---|
| `通知设置` | 查看当前配置 |
| `通知设置 <参数> <值>` | 改配置 |
| `发送统计` / `重置发送统计` | 发送统计 |
| `通知帮助` | 查看指令帮助 |

---

## 配置项（后台 → 插件配置）

| 配置 | 默认 | 说明 |
|---|---|---|
| `delay` | 1.5 | 每条消息发送间隔（秒） |
| `max_concurrent` | 1 | 并发发送数（1=串行） |
| `retry_times` | 3 | 失败重试次数 |
| `retry_delay` | 3.0 | 重试等待间隔（秒） |
| `send_timeout` | 60 | 单次发送超时（秒） |
| `auto_retry` | true | 是否自动重试 |
| `confirm_before_send` | false | 发送前是否预览确认 |
| `show_group_name` | true | 结果是否显示群名 |
| `mode` | blacklist | blacklist=黑名单 / whitelist=白名单 |
| `max_message_length` | 5000 | 消息最大长度（超出截断） |
| `anti_shield` | true | 随机后缀：每条消息末尾追随机字符 |
| `anti_shield_len` | 4 | 随机后缀长度（1~32） |
| `anti_shield_type` | mixed | 后缀字符：mixed=小写字母+数字 / digits=纯数字 / letters=字母 |

---

## 注意

- 会给目标群真实发消息（黑名单/白名单生效），请先 `通知预览` 看清楚
- 群号 / 黑名单 / 统计等数据存在插件目录下（`blacklist.json`、`whitelist.json`、`send_stats.json`）
- 仅支持 OneBot v11 接口；只测试过 SnowLuma 框架，其他框架未知

## 许可证

MIT（见 `LICENSE`）
