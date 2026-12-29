"""
通知插件 v2.3.0
================
支持：指定通知送、全群通知、黑/白名单、并发发送、自动重试、群名显示

【v2.3.0 新增】支持视频/语音通知
  现在通知或发送到指定群时，附带视频或语音消息也能正常转发。
  提示语会根据内容显示「🎬含视频」或「📷含图片」。

【v2.2.0 新增】支持转发聊天记录（Forward/Nodes）
  现在通知或发送到指定群时，附带合并转发消息（聊天记录）也能正常转发。

【v2.1.0 新增】文字+多图混合保留顺序
  现在通知时，文字和多张图片会按照你在消息中发送的原始顺序排列。
  例如：文字A + 图片1 + 文字B + 图片2 → 通知出也是文字A 图片1 文字B 图片2

【v2.2.0 修复】
  • fallback降级时重复调用，浪费性能
  • 旧版AstrBot缺少Forward/Node/Nodes保护，防止NameError

【v2.1.0 修复】
  • 关键词筛选时关键词字串不会泄露到消息内容中
  • 支持纯图片通知（通知 + 无文字 + 仅图片）
  • 消息链为None时不会崩溃

命令列表：
  • 发送群 <群号...> <消息>     — 发送到指定群（支持多个群号 + 图片）
  • 通知 <消息>                  — 发送到所有群（自动跳过黑名单/白名单）
  • 停止发送                     — 取消当前发送任务
  • 屏蔽群 <群号...>             — 加入黑名单
  • 解除屏蔽群 <群号...>         — 移出黑名单
  • 查看屏蔽列表                 — 查看黑名单
  • 白名单模式                   — 切换为白名单模式
  • 黑名单模式                   — 切换为黑名单模式
  • 查看白名单                   — 查看白名单
  • 添加白名单 <群号...>         — 添加白名单
  • 移除白名单 <群号...>         — 移除白名单
  • 通知设置 [参数] [值]         — 查看/修改配置
  • 通知预览 [关键词:xxx]        — 预览将要发送的群列表
  • 发送统计                     — 查看发送统计
"""

import re
import asyncio
import random, string
import json
import os
import shutil
import time
from datetime import datetime
from typing import List, Dict, Any, Set, Optional, Tuple
from dataclasses import dataclass

from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api.star import Context, Star, register
from astrbot.api import logger

def _debug_log(msg: str):
    """调试日志（走 logger.debug，不落文件）"""
    try:
        logger.debug(msg)
    except Exception:
        pass

# 尝试导入消息组件
try:
    from astrbot.core.message.components import Image, Plain, Video, Record, Forward, Node, Nodes, Reply
except ImportError:
    try:
        from astrbot.core.message.components import Image, Plain
        Video = None
        Record = None
        Forward = None
        Node = None
        Nodes = None
        Reply = None
    except ImportError:
        try:
            from astrbot.core.message.components import Image
            Plain = None
            Video = None
            Record = None
            Forward = None
            Node = None
            Nodes = None
            Reply = None
        except ImportError:
            Image = None
            Plain = None
            Video = None
            Record = None
            Reply = None
            Forward = None
            Node = None
            Nodes = None


# ======================================================================
#  数据模型
# ======================================================================

@dataclass
class SendStats:
    """发送统计数据"""
    total_sent: int = 0
    total_success: int = 0
    total_fail: int = 0
    total_cancelled: int = 0
    last_send_time: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "total_sent": self.total_sent,
            "total_success": self.total_success,
            "total_fail": self.total_fail,
            "total_cancelled": self.total_cancelled,
            "last_send_time": self.last_send_time,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "SendStats":
        return cls(
            total_sent=d.get("total_sent", 0),
            total_success=d.get("total_success", 0),
            total_fail=d.get("total_fail", 0),
            total_cancelled=d.get("total_cancelled", 0),
            last_send_time=d.get("last_send_time"),
        )


# ======================================================================
#  工具函数：判断/提取消息组件内容
# ======================================================================

def _is_plain_component(comp) -> bool:
    """判断消息组件是否为文本类型"""
    if Plain is not None and isinstance(comp, Plain):
        return True
    if type(comp).__name__ == "Plain":
        return True
    if hasattr(comp, "type") and getattr(comp, "type", "") in ("text", "plain"):
        return True
    return False


def _get_plain_text(comp) -> str:
    """从文本组件中提取字符串"""
    try:
        if hasattr(comp, "text"):
            return str(comp.text)
        if hasattr(comp, "__str__") and callable(comp.__str__):
            return str(comp)
        if hasattr(comp, "data") and isinstance(comp.data, dict):
            return str(comp.data.get("text", ""))
    except Exception:
        pass
    if not isinstance(comp, dict):
        return str(comp)
    return comp.get("data", {}).get("text", "")


def _is_image_component(comp) -> bool:
    """判断消息组件是否为图片类型"""
    if Image is not None and isinstance(comp, Image):
        return True
    if type(comp).__name__ == "Image":
        return True
    if hasattr(comp, "type") and getattr(comp, "type", "") == "image":
        return True
    return False


def _get_image_source(comp) -> Optional[str]:
    """从图片组件中提取图片源（url/file/path）"""
    try:
        if Image is not None and isinstance(comp, Image):
            return comp.url or comp.file or comp.path
        if hasattr(comp, "url"):
            return comp.url
        if hasattr(comp, "file"):
            return comp.file
        if hasattr(comp, "data") and isinstance(comp.data, dict):
            return comp.data.get("url") or comp.data.get("file")
    except Exception:
        pass
    return None


def _is_video_component(comp) -> bool:
    """判断消息组件是否为视频类型"""
    if Video is not None and isinstance(comp, Video):
        return True
    if type(comp).__name__ == "Video":
        return True
    if hasattr(comp, "type") and getattr(comp, "type", "") == "video":
        return True
    return False


def _get_video_source(comp) -> Optional[str]:
    """从视频组件中提取视频源（url/file/path）"""
    try:
        if Video is not None and isinstance(comp, Video):
            result = comp.file or comp.path
            if not result and hasattr(comp, "url"):
                result = comp.url
            _debug_log(f"_get_video_source: Video file={comp.file!r}, path={comp.path!r}, url={getattr(comp,'url','?N/A')}, result={result!r}")
            return result
        if hasattr(comp, "url"):
            return comp.url
        if hasattr(comp, "file"):
            return comp.file
        if hasattr(comp, "data") and isinstance(comp.data, dict):
            return comp.data.get("url") or comp.data.get("file")
    except Exception:
        pass
    return None


def _is_record_component(comp) -> bool:
    """判断消息组件是否为语音类型"""
    if Record is not None and isinstance(comp, Record):
        return True
    if type(comp).__name__ == "Record":
        return True
    if hasattr(comp, "type") and getattr(comp, "type", "") in ("record", "voice"):
        return True
    return False


def _get_record_source(comp) -> Optional[str]:
    """从语音组件中提取语音源（url/file/path）"""
    try:
        if Record is not None and isinstance(comp, Record):
            return comp.url or comp.file or comp.path
        if hasattr(comp, "url"):
            return comp.url
        if hasattr(comp, "file"):
            return comp.file
        if hasattr(comp, "data") and isinstance(comp.data, dict):
            return comp.data.get("url") or comp.data.get("file")
    except Exception:
        pass
    return None


def _is_forward_component(comp) -> bool:
    """判断消息组件是否为转发消息（Forward/Nodes）"""
    if Forward is not None and isinstance(comp, (Forward, Nodes)):
        return True
    if type(comp).__name__ in ("Forward", "Nodes"):
        return True
    if hasattr(comp, "type") and getattr(comp, "type", "") in ("forward", "nodes"):
        return True
    return False


def _is_reply_component(comp) -> bool:
    """判断消息组件是否为引用/回复类型"""
    if Reply is not None and isinstance(comp, Reply):
        return True
    if type(comp).__name__ == "Reply":
        return True
    if hasattr(comp, "type") and getattr(comp, "type", "") == "reply":
        return True
    return False


def _is_file_component(comp) -> bool:
    """判断消息组件是否为文件类型"""
    result = False
    if type(comp).__name__ == "File":
        result = True
    if hasattr(comp, "type") and getattr(comp, "type", "") == "File":
        result = True
    _debug_log(f"_is_file_component: type={type(comp).__name__}, name={getattr(comp,'name','?')!r}, result={result}")
    return result

def _get_file_source(comp) -> Optional[str]:
    """从文件组件中提取文件源（优先url）"""
    try:
        url = getattr(comp, "url", None) or ""
        if url:
            return url
        file_ = getattr(comp, "file_", None) or ""
        if file_:
            return file_
    except Exception:
        pass
    return None

def _is_video_filename(name: str) -> bool:
    """根据文件名判断是否为常见视频格式"""
    ext = name.lower().rsplit('.', 1)[-1] if '.' in name else ''
    return ext in ('mp4', 'mov', 'avi', 'mkv', 'webm', 'flv', 'wmv', 'm4v', '3gp', 'ts', 'mts')


def _extract_media_from_chain(chain) -> tuple:
    """从组件链中提取所有媒体，返回 (parts, has_image, has_video)
    
    递归处理，支持链中含 Reply（引用消息）。
    """
    parts = []
    has_image = False
    has_video = False
    
    if chain is None:
        return parts, has_image, has_video
    
    for comp in chain:
        if _is_image_component(comp):
            img_src = _get_image_source(comp)
            if img_src:
                # 检查文件是否存在，不存在则跳过（可能被清理了）
                if os.path.isfile(img_src):
                    parts.append(f"[CQ:image,file={img_src}]")
                    has_image = True
                else:
                    _debug_log(f"_extract_media: 图片文件不存在，跳过: {img_src}")
        elif _is_video_component(comp):
            video_src = _get_video_source(comp)
            if video_src:
                if os.path.isfile(video_src):
                    parts.append(f"[CQ:video,file={video_src}]")
                    has_video = True
                else:
                    _debug_log(f"_extract_media: 视频文件不存在，跳过: {video_src}")
        elif _is_record_component(comp):
            record_src = _get_record_source(comp)
            if record_src and os.path.isfile(record_src):
                parts.append(f"[CQ:record,file={record_src}]")
                has_video = True
        elif _is_file_component(comp):
            file_name = getattr(comp, "name", "") or ""
            file_src = _get_file_source(comp)
            _debug_log(f"_extract_media: File name={file_name!r}, src={file_src!r}")
            if file_src and file_name:
                if _is_video_filename(file_name):
                    parts.append(f"[CQ:video,file={file_src}]")
                    has_video = True
                else:
                    parts.append(f"[文件: {file_name}]")
                    has_image = True
        elif _is_forward_component(comp) and type(comp).__name__ == "Forward":
            forward_id = getattr(comp, "id", "")
            if forward_id:
                parts.append(f"[CQ:forward,id={forward_id}]")
                has_image = True
        elif _is_forward_component(comp) and type(comp).__name__ == "Nodes":
            try:
                import json as _json
                nodes_data = comp.toDict()
                json_str = _json.dumps(nodes_data, ensure_ascii=False)
                parts.append(f"[CQ:json,data={json_str}]")
                has_image = True
            except Exception:
                parts.append("[聊天记录]")
        elif _is_reply_component(comp):
            # 递归提取引用消息中的媒体
            reply_chain = getattr(comp, "chain", None)
            if reply_chain:
                sub_parts, sub_img, sub_vid = _extract_media_from_chain(reply_chain)
                parts.extend(sub_parts)
                if sub_img:
                    has_image = True
                if sub_vid:
                    has_video = True
    
    return parts, has_image, has_video


# ======================================================================
#  主插件类
# ======================================================================

@register("astrbot_plugin_send_group", "szh71116-commits",
          "群通知：向所有群/指定群推送文字、图片、视频、合并转发，支持黑白名单、并发、重试、随机后缀", "2.3.3")
class SendGroupPlugin(Star):
    def __init__(self, context: Context, config: dict = None):
        super().__init__(context)
        self.config = config or {}
        self._cancel_flags: Dict[str, bool] = {}
        self._running_sessions: Set[str] = set()
        self._confirm_flags: Dict[str, Optional[bool]] = {}
        self._load_config()
        self._init_data_files()

    # ==================================================================
    #  文件路径
    # ==================================================================

    def _plugin_dir(self) -> str:
        """数据目录：优先用 StarTools.get_data_dir()（data/plugin_data/<插件名>），失败才回退插件目录"""
        try:
            from astrbot.api.star import StarTools
            d = str(StarTools.get_data_dir("astrbot_plugin_send_group"))
        except Exception:
            d = os.path.dirname(__file__)
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass
        return d

    def _config_path(self) -> str:
        return os.path.join(self._plugin_dir(), "config.json")

    def _blacklist_path(self) -> str:
        return os.path.join(self._plugin_dir(), "blacklist.json")

    def _whitelist_path(self) -> str:
        return os.path.join(self._plugin_dir(), "whitelist.json")

    def _stats_path(self) -> str:
        return os.path.join(self._plugin_dir(), "send_stats.json")

    # ==================================================================
    #  初始化
    # ==================================================================

    def _init_data_files(self):
        """确保数据文件存在；老版本放在插件目录的数据，首次自动迁移到数据目录"""
        _old_dir = os.path.dirname(__file__)
        for _fn in ("blacklist.json", "whitelist.json", "send_stats.json", "config.json"):
            _new = os.path.join(self._plugin_dir(), _fn)
            _old = os.path.join(_old_dir, _fn)
            if not os.path.exists(_new) and os.path.exists(_old) and os.path.abspath(_old) != os.path.abspath(_new):
                try:
                    shutil.copy2(_old, _new)
                except Exception:
                    pass
        for path, default in [
            (self._blacklist_path(), []),
            (self._whitelist_path(), []),
            (self._stats_path(), SendStats().to_dict()),
        ]:
            if not os.path.exists(path):
                try:
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump(default, f, ensure_ascii=False, indent=2)
                except Exception as e:
                    logger.error(f"初始化文件失败 {path}: {e}")

    def _load_config(self):
        """加载配置，优先级：管理面板 > config.json > 代码默认值"""
        defaults = {
            "delay": 0.2,
            "max_concurrent": 3,
            "retry_times": 1,
            "retry_delay": 1.0,
            "send_timeout": 30,
            "auto_retry": True,
            "confirm_before_send": True,
            "anti_shield": True,
            "anti_shield_len": 4,
            "anti_shield_type": "mixed",
            "show_group_name": True,
            "mode": "blacklist",
            "max_message_length": 5000,
        }
        try:
            path = self._config_path()
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    user_cfg = json.load(f)
                defaults.update(user_cfg)
        except Exception as e:
            logger.error(f"加载配置失败: {e}")

        # 管理面板配置（self.config）优先级最高
        if self.config:
            for key in defaults:
                if key in self.config and self.config[key] is not None:
                    defaults[key] = self.config[key]

        self.cfg = defaults

    def _save_config(self) -> bool:
        """保存配置到文件，并同步到管理面板配置（支持 AstrBotConfig 持久化）"""
        try:
            with open(self._config_path(), "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, ensure_ascii=False, indent=2)
            # 同步回管理面板配置，并持久化到框架配置文件
            if self.config:
                for key in self.cfg:
                    if key in self.config:
                        self.config[key] = self.cfg[key]
                # 如果 self.config 是 AstrBotConfig，调用 save_config() 持久化
                if hasattr(self.config, 'save_config'):
                    self.config.save_config()
            return True
        except Exception as e:
            logger.error(f"保存配置失败: {e}")
            return False

    # ==================================================================
    #  名单管理（黑名单/白名单通用）
    # ==================================================================

    def _load_list(self, path: str) -> Set[str]:
        """从 JSON 文件加载列表"""
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    return set(str(g).strip() for g in data)
            return set()
        except Exception as e:
            logger.error(f"读取列表失败 {path}: {e}")
            return set()

    def _save_list(self, path: str, data: Set[str]) -> bool:
        """保存列表到 JSON 文件"""
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(sorted(data), f, ensure_ascii=False, indent=2)
            return True
        except Exception as e:
            logger.error(f"保存列表失败 {path}: {e}")
            return False

    def _load_blacklist(self) -> Set[str]:
        return self._load_list(self._blacklist_path())

    def _save_blacklist(self, data: Set[str]) -> bool:
        return self._save_list(self._blacklist_path(), data)

    def _load_whitelist(self) -> Set[str]:
        return self._load_list(self._whitelist_path())

    def _save_whitelist(self, data: Set[str]) -> bool:
        return self._save_list(self._whitelist_path(), data)

    # ==================================================================
    #  发送统计
    # ==================================================================

    def _load_stats(self) -> SendStats:
        try:
            path = self._stats_path()
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    return SendStats.from_dict(json.load(f))
        except Exception as e:
            logger.error(f"读取统计失败: {e}")
        return SendStats()

    def _save_stats(self, stats: SendStats):
        try:
            with open(self._stats_path(), "w", encoding="utf-8") as f:
                json.dump(stats.to_dict(), f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"保存统计失败: {e}")

    def _update_stats(self, success: int, fail: int, cancelled: bool = False):
        stats = self._load_stats()
        stats.total_sent += success + fail
        stats.total_success += success
        stats.total_fail += fail
        if cancelled:
            stats.total_cancelled += 1
        stats.last_send_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._save_stats(stats)

    # ==================================================================
    #  消息构建（核心：保留原始顺序）
    # ==================================================================
    #
    #  v2.1.0 核心改进：
    #  遍历消息链，按用户在消息中发送的顺序提取文字和图片，
    #  自动去掉命令前缀，实现文字+多图混合排列。
    #
    #  例如用户发送：通知 通知：+ 图片1 + 明天开会 + 图片2
    #  通知出：通知： [CQ:image] 明天开会 [CQ:image]
    # ==================================================================

    def _build_preserved_message(self, event: AstrMessageEvent,
                                  command: str) -> Tuple[str, bool, bool]:
        """【v2.1.0】保留原始顺序构建消息

        遍历消息链，按原始顺序提取文字和图片组件。
        自动去掉命令前缀（如"通知"、"发送群"等）。
        支持文字与多张图片按发送顺序混合排列。

        参数:
            event: 消息事件
            command: 命令前缀（如"通知"），用于从文本中剥离

        返回:
            (完整消息字符串, 是否包含图片)
        """
        parts = []
        has_image = False
        has_video = False

        try:
            message_chain = event.message_obj.message
            if message_chain is None:
                return "", False, False

            for comp in message_chain:
                # 处理文本组件
                if _is_plain_component(comp):
                    text = _get_plain_text(comp)
                    if text is None:
                        continue
                    text = str(text)
                    # 去掉开头可能的唤醒词（如 & / @等）和指令前缀
                    cmd_pat = re.escape(command) + (r"|群发" if command == "通知" else "")
                    text = re.sub(
                        r"^[&/＠@]?\s*(?:" + cmd_pat + r")\s*",
                        "",
                        text,
                    )
                    if text.strip():
                        parts.append(text.strip())
                    continue

                # 处理图片组件
                if _is_image_component(comp):
                    img_src = _get_image_source(comp)
                    if img_src:
                        parts.append(f"[CQ:image,file={img_src}]")
                        has_image = True
                    continue

                # 处理视频组件
                if _is_video_component(comp):
                    video_src = _get_video_source(comp)
                    if video_src:
                        parts.append(f"[CQ:video,file={video_src}]")
                        has_video = True
                    continue

                # 处理语音组件
                if _is_record_component(comp):
                    record_src = _get_record_source(comp)
                    if record_src:
                        parts.append(f"[CQ:record,file={record_src}]")
                        has_video = True
                    continue

                # 处理文件组件（可能是视频文件）
                if _is_file_component(comp):
                    file_name = getattr(comp, "name", "") or ""
                    file_src = _get_file_source(comp)
                    if file_src and file_name:
                        if _is_video_filename(file_name):
                            parts.append(f"[CQ:video,file={file_src}]")
                            has_video = True
                        else:
                            parts.append(f"[文件: {file_name}]")
                            has_image = True
                    continue

                # 处理转发消息（按ID转发）
                if _is_forward_component(comp) and type(comp).__name__ == "Forward":
                    forward_id = getattr(comp, "id", "")
                    if forward_id:
                        parts.append(f"[CQ:forward,id={forward_id}]")
                        has_image = True
                    continue

                # 处理合并转发（聊天记录）
                if _is_forward_component(comp) and type(comp).__name__ == "Nodes":
                    try:
                        import json as _json
                        nodes_data = comp.toDict()
                        json_str = _json.dumps(nodes_data, ensure_ascii=False)
                        parts.append(f"[CQ:json,data={json_str}]")
                        has_image = True
                    except Exception:
                        parts.append("[聊天记录]")
                        has_image = True
                    continue

                # 处理引用消息（提取被引用消息中的媒体）
                if _is_reply_component(comp):
                    reply_chain = getattr(comp, "chain", None)
                    reply_id = getattr(comp, "id", "?")
                    reply_msg_str = getattr(comp, "message_str", "")
                    _debug_log(f"Reply: id={reply_id}, chain_len={len(reply_chain) if reply_chain else 0}, msg_str='{reply_msg_str}'")
                    if reply_chain:
                        for i, sub in enumerate(reply_chain):
                            info = f"chain[{i}]: type={type(sub).__name__}"
                            if hasattr(sub, "file"): info += f", file={getattr(sub,'file','?')}"
                            if hasattr(sub, "url"): info += f", url={getattr(sub,'url','?')}"
                            if hasattr(sub, "path"): info += f", path={getattr(sub,'path','?')}"
                            _debug_log(info)
                    if reply_chain:
                        sub_parts, sub_img, sub_vid = _extract_media_from_chain(reply_chain)
                        _debug_log(f"extract: parts={sub_parts}, img={sub_img}, vid={sub_vid}")
                        parts.extend(sub_parts)
                        if sub_img:
                            has_image = True
                        if sub_vid:
                            has_video = True
                    continue

        except Exception as e:
            logger.error(f"构建保留顺序消息失败: {e}")
            # 降级：传空文本，只提取图片（至少保留图片）
            fallback_msg = self._build_full_message_fallback(event, "")
            return fallback_msg, bool(fallback_msg and "[CQ:image" in fallback_msg), bool(fallback_msg and "[CQ:video" in fallback_msg)

        msg = " ".join(parts) if parts else ""
        max_len = self.cfg.get("max_message_length", 5000)
        if len(msg) > max_len:
            msg = msg[:max_len]
            logger.warning(f"消息过长已截断（{max_len}字符）")

        return msg, has_image, has_video

    def _build_full_message_fallback(self, event: AstrMessageEvent,
                                      text: str) -> str:
        """降级方案：如果保留顺序构建失败，使用旧方法"""
        parts = [text] if text else []
        try:
            chain = event.message_obj.message
            if chain is None:
                return " ".join(parts) if parts else ""
            for comp in chain:
                if _is_image_component(comp):
                    img_src = _get_image_source(comp)
                    if img_src:
                        parts.append(f"[CQ:image,file={img_src}]")
                elif _is_video_component(comp):
                    video_src = _get_video_source(comp)
                    if video_src:
                        parts.append(f"[CQ:video,file={video_src}]")
                elif _is_record_component(comp):
                    record_src = _get_record_source(comp)
                    if record_src:
                        parts.append(f"[CQ:record,file={record_src}]")
                elif _is_file_component(comp):
                    file_name = getattr(comp, "name", "") or ""
                    file_src = _get_file_source(comp)
                    if file_src and file_name:
                        if _is_video_filename(file_name):
                            parts.append(f"[CQ:video,file={file_src}]")
                        else:
                            parts.append(f"[文件: {file_name}]")
                elif _is_forward_component(comp) and type(comp).__name__ == "Forward":
                    forward_id = getattr(comp, "id", "")
                    if forward_id:
                        parts.append(f"[CQ:forward,id={forward_id}]")
                elif _is_forward_component(comp) and type(comp).__name__ == "Nodes":
                    try:
                        import json as _json
                        nodes_data = comp.toDict()
                        json_str = _json.dumps(nodes_data, ensure_ascii=False)
                        parts.append(f"[CQ:json,data={json_str}]")
                    except Exception:
                        parts.append("[聊天记录]")
                elif _is_reply_component(comp):
                    reply_chain = getattr(comp, "chain", None)
                    reply_id = getattr(comp, "id", "?")
                    reply_msg_str = getattr(comp, "message_str", "")
                    logger.info(f"[DEBUG-f] 发现 Reply: id={reply_id}, chain长度={len(reply_chain) if reply_chain else 0}, message_str='{reply_msg_str}'")
                    if reply_chain:
                        for i, sub in enumerate(reply_chain):
                            logger.info(f"[DEBUG-f] chain[{i}]: type={type(sub).__name__}, file={getattr(sub,'file','?')}, url={getattr(sub,'url','?')}, path={getattr(sub,'path','?')}")
                    if reply_chain:
                        sub_parts, _, _ = _extract_media_from_chain(reply_chain)
                        logger.info(f"[DEBUG-f] 提取结果: parts={sub_parts}")
                        parts.extend(sub_parts)
        except Exception:
            pass
        return " ".join(parts) if parts else ""

    def _build_full_message(self, event: AstrMessageEvent, text: str) -> str:
        """（旧方法）组合文字 + 图片（文字在前，图片在后）

        用于 send_group 命令（发送群 <群号> <消息>），
        因为该命令的格式决定了群号在中间，无法用保留顺序方式。
        也用于 send_all_groups 中有关键词过滤的场景，避免关键词泄露。
        """
        parts = [text] if text else []
        try:
            chain = event.message_obj.message
            _debug_log(f"_build_full_message: text='{text}', chain_len={len(chain) if chain else 0}")
            if chain is None:
                return " ".join(parts) if parts else ""
            for comp in chain:
                comp_type = type(comp).__name__
                _debug_log(f"_build_full_message: comp type={comp_type}")
                if _is_image_component(comp):
                    img_src = _get_image_source(comp)
                    _debug_log(f"_build_full_message: image src={img_src!r}")
                    if img_src and os.path.isfile(img_src):
                        parts.append(f"[CQ:image,file={img_src}]")
                    elif img_src:
                        _debug_log(f"_build_full_message: 图片文件不存在，跳过: {img_src}")
                elif _is_video_component(comp):
                    video_src = _get_video_source(comp)
                    _debug_log(f"_build_full_message: video src={video_src!r}")
                    if video_src and os.path.isfile(video_src):
                        parts.append(f"[CQ:video,file={video_src}]")
                    elif video_src:
                        _debug_log(f"_build_full_message: 视频文件不存在，跳过: {video_src}")
                elif _is_record_component(comp):
                    record_src = _get_record_source(comp)
                    _debug_log(f"_build_full_message: record src={record_src!r}")
                    if record_src:
                        parts.append(f"[CQ:record,file={record_src}]")
                elif _is_file_component(comp):
                    file_name = getattr(comp, "name", "") or ""
                    file_src = _get_file_source(comp)
                    _debug_log(f"_build_full_message: File name={file_name!r}, src={file_src!r}")
                    if file_src and file_name:
                        if _is_video_filename(file_name):
                            parts.append(f"[CQ:video,file={file_src}]")
                        else:
                            parts.append(f"[文件: {file_name}]")
                elif _is_forward_component(comp) and type(comp).__name__ == "Forward":
                    forward_id = getattr(comp, "id", "")
                    _debug_log(f"_build_full_message: Forward id={forward_id!r}")
                    if forward_id:
                        parts.append(f"[CQ:forward,id={forward_id}]")
                elif _is_forward_component(comp) and type(comp).__name__ == "Nodes":
                    _debug_log(f"_build_full_message: Nodes")
                    try:
                        import json as _json
                        nodes_data = comp.toDict()
                        json_str = _json.dumps(nodes_data, ensure_ascii=False)
                        parts.append(f"[CQ:json,data={json_str}]")
                    except Exception:
                        parts.append("[聊天记录]")
                elif _is_reply_component(comp):
                    reply_chain = getattr(comp, "chain", None)
                    _debug_log(f"_build_full_message: Reply chain_len={len(reply_chain) if reply_chain else 0}")
                    if reply_chain:
                        for i, sub in enumerate(reply_chain):
                            _debug_log(f"_build_full_message: Reply[{i}] type={type(sub).__name__}, attrs={ {k: repr(v) for k,v in sub.__dict__.items() if not k.startswith('_')} }")
                        sub_parts, sub_img, sub_vid = _extract_media_from_chain(reply_chain)
                        _debug_log(f"_build_full_message: Reply extract parts={sub_parts}, img={sub_img}, vid={sub_vid}")
                        parts.extend(sub_parts)
        except Exception as e:
            _debug_log(f"_build_full_message: exception={e}")
        msg = " ".join(parts) if parts else ""
        max_len = self.cfg.get("max_message_length", 5000)
        if len(msg) > max_len:
            msg = msg[:max_len]
        return msg

    # ==================================================================
    #  群操作
    # ==================================================================

    async def _get_groups(self, event: AstrMessageEvent) -> List[Dict[str, Any]]:
        """获取群列表及群名"""
        try:
            if hasattr(event.bot, "api") and hasattr(event.bot.api, "call_action"):
                resp = await event.bot.api.call_action("get_group_list", no_cache=True)
                if isinstance(resp, list):
                    return resp
                if isinstance(resp, dict) and "data" in resp:
                    return resp["data"]
                if isinstance(resp, dict) and "groups" in resp:
                    return resp["groups"]
            if hasattr(event.bot, "get_group_list"):
                resp = await event.bot.get_group_list()
                if isinstance(resp, list):
                    return resp
                if isinstance(resp, dict) and "data" in resp:
                    return resp["data"]
            if hasattr(event.bot, "client"):
                client = event.bot.client
                if hasattr(client, "api") and hasattr(client.api, "call_action"):
                    resp = await client.api.call_action("get_group_list", no_cache=True)
                    if isinstance(resp, list):
                        return resp
                    if isinstance(resp, dict) and "data" in resp:
                        return resp["data"]
        except Exception as e:
            raise Exception(f"获取群列表失败: {e}")
        raise Exception("无法获取群列表，不支持的平台或版本")


    def _get_group_name(self, group: Dict[str, Any]) -> str:
        """从群信息中提取群名"""
        return group.get("group_name") or group.get("name") or ""

    def _add_anti_shield(self, msg: str) -> str:
        """在消息末尾添加随机字符，防止被QQ屏蔽（开关/长度/字符集 均可在插件配置里改）"""
        if not msg:
            return msg
        if not self.cfg.get("anti_shield", True):
            return msg
        try:
            n = int(self.cfg.get("anti_shield_len", 4) or 4)
        except Exception:
            n = 4
        n = max(1, min(32, n))
        typ = str(self.cfg.get("anti_shield_type", "mixed") or "mixed").lower()
        if typ == "digits":
            pool = string.digits
        elif typ == "letters":
            pool = string.ascii_letters
        else:
            pool = string.ascii_lowercase + string.digits
        suffix = ''.join(random.choices(pool, k=n))
        return msg + " [" + suffix + "]"

    async def _send_group_msg(self, event: AstrMessageEvent,
                              group_id: int, message: str) -> bool:
        """发送消息到指定群，支持重试"""
        message = self._add_anti_shield(message)
        max_retry = self.cfg.get("retry_times", 0) if self.cfg.get("auto_retry") else 0
        retry_delay = self.cfg.get("retry_delay", 1.0)
        timeout = self.cfg.get("send_timeout", 30)
        attempts = max_retry + 1

        for attempt in range(attempts):
            try:
                bot = event.bot
                if bot is None:
                    logger.error("event.bot 为 None，无法发送")
                    return False

                if hasattr(bot, "api") and hasattr(bot.api, "call_action"):
                    await asyncio.wait_for(
                        bot.api.call_action(
                            "send_group_msg", group_id=group_id, message=message
                        ),
                        timeout=timeout,
                    )
                    return True
                if hasattr(bot, "send_group_msg"):
                    await asyncio.wait_for(
                        bot.send_group_msg(group_id=group_id, message=message),
                        timeout=timeout,
                    )
                    return True
                if hasattr(bot, "client"):
                    client = bot.client
                    if client and hasattr(client, "api") and hasattr(client.api, "call_action"):
                        await asyncio.wait_for(
                            client.api.call_action(
                                "send_group_msg",
                                group_id=group_id,
                                message=message,
                            ),
                            timeout=timeout,
                        )
                        return True
                logger.error(f"不支持的平台，无法发送消息到群 {group_id}")
                return False
            except asyncio.TimeoutError:
                logger.warning(
                    f"发送到群 {group_id} 超时（第{attempt+1}/{attempts}次）"
                )
                if attempt < attempts - 1:
                    await asyncio.sleep(retry_delay)
            except Exception as e:
                logger.error(
                    f"发送消息到群 {group_id} 失败: {e}（第{attempt+1}/{attempts}次）"
                )
                if attempt < attempts - 1:
                    await asyncio.sleep(retry_delay)
        return False

    def _get_session_id(self, event: AstrMessageEvent) -> str:
        return f"{event.get_sender_id()}:{event.unified_msg_origin}"

    # ==================================================================
    #  发送循环（支持并发）
    # ==================================================================

    async def _do_send_loop(
        self,
        event: AstrMessageEvent,
        group_ids: List[int],
        message: str,
        group_map: Dict[int, str] = None,
    ) -> Tuple[int, int, List[str], bool]:
        """执行发送循环，支持并发控制

        返回：(成功数, 失败数, 失败群列表, 是否被取消)
        """
        session_id = self._get_session_id(event)
        delay = self.cfg.get("delay", 0.2)
        max_concurrent = self.cfg.get("max_concurrent", 3)
        group_map = group_map or {}

        if max_concurrent <= 1:
            return await self._do_send_serial(
                event, group_ids, message, group_map, session_id, delay
            )
        else:
            return await self._do_send_concurrent(
                event, group_ids, message, group_map, session_id,
                delay, max_concurrent
            )

    async def _do_send_serial(
        self, event, group_ids, message, group_map, session_id, delay
    ) -> Tuple[int, int, List[str], bool]:
        """串行发送"""
        success_count = 0
        fail_count = 0
        fail_info = []

        for gid in group_ids:
            if self._cancel_flags.get(session_id, False):
                logger.info(f"用户 {session_id} 取消了通知")
                break

            try:
                result = await self._send_group_msg(event, gid, message)
            except Exception as e:
                logger.error(f"发送到群 {gid} 发生意外异常: {e}")
                result = False

            if result:
                success_count += 1
            else:
                fail_count += 1
                gname = group_map.get(gid, "")
                fail_info.append(f"{gid}({gname})" if gname else str(gid))

            await asyncio.sleep(delay)

        cancelled = self._cancel_flags.pop(session_id, False)
        return success_count, fail_count, fail_info, cancelled

    async def _do_send_concurrent(
        self, event, group_ids, message, group_map, session_id,
        delay, max_concurrent
    ) -> Tuple[int, int, List[str], bool]:
        """并发发送 - 使用信号量控制并发数"""
        semaphore = asyncio.Semaphore(max_concurrent)
        results: Dict[int, Optional[bool]] = {}
        fail_info: List[str] = []
        fail_lock = asyncio.Lock()

        async def send_one(index, gid):
            """单个发送任务，独立异常保护"""
            try:
                if self._cancel_flags.get(session_id, False):
                    results[index] = None
                    return

                async with semaphore:
                    if self._cancel_flags.get(session_id, False):
                        results[index] = None
                        return

                    result = await self._send_group_msg(event, gid, message)
                    results[index] = result

                    if not result:
                        gname = group_map.get(gid, "")
                        async with fail_lock:
                            fail_info.append(
                                f"{gid}({gname})" if gname else str(gid)
                            )

                    await asyncio.sleep(delay)
            except asyncio.CancelledError:
                results[index] = None
                raise
            except Exception as e:
                logger.error(f"发送到群 {gid} 并发任务异常: {e}")
                results[index] = False
                gname = group_map.get(gid, "")
                async with fail_lock:
                    fail_info.append(f"{gid}({gname})" if gname else str(gid))

        tasks = [send_one(i, gid) for i, gid in enumerate(group_ids)]
        await asyncio.gather(*tasks, return_exceptions=True)

        cancelled = self._cancel_flags.pop(session_id, False)

        fail_info.sort(
            key=lambda x: int(x.split("(")[0]) if "(" in x else int(x)
        )

        success_count = sum(1 for r in results.values() if r is True)
        fail_count = sum(1 for r in results.values() if r is False)
        return success_count, fail_count, fail_info, cancelled

    # ==================================================================
    #  结果消息构建
    # ==================================================================

    def _build_result_msg(
        self, total: int, success_count: int,
        fail_count: int, fail_groups: list, cancelled: bool,
        has_image: bool = False, has_video: bool = False,
    ) -> str:
        """构建结果消息"""
        remaining = total - success_count - fail_count

        if cancelled:
            msg = f"⏹️ 已停止发送！\n✅ 已发送: {success_count} 个群"
            if fail_count > 0:
                fail_str = "、".join(fail_groups[:10])
                if len(fail_groups) > 10:
                    fail_str += f"... 等{len(fail_groups)}个"
                msg += f"\n❌ 失败: {fail_count} 个群（{fail_str}）"
            if remaining > 0:
                msg += f"\n⏭️ 剩余未发送: {remaining} 个群"
        else:
            type_hint = " 📷" if has_image else " 🎬" if has_video else ""
            msg = f"✅ 发送完成{type_hint}！成功: {success_count}/{total} 个群"
            if fail_count > 0:
                fail_str = "、".join(fail_groups[:10])
                if len(fail_groups) > 10:
                    fail_str += f"... 等{len(fail_groups)}个"
                msg += f"\n❌ 失败: {fail_count} 个群（{fail_str}）"

        return msg

    # ==================================================================
    #  命令：发送群（指定群）
    # ==================================================================
    #  使用旧方法 _build_full_message（文字在前，图片在后）
    #  因为命令格式"发送群 <群号> <消息>"决定群号在中间，无法保留顺序
    # ==================================================================

    @filter.command("发送群")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def send_group(self, event: AstrMessageEvent):
        """发送消息到指定群。格式: 发送群 <群号1> [群号2 ...] <消息>"""
        text = event.get_message_str().strip()

        match = re.match(r"^发送群\s+([\s\S]+)$", text)
        if not match:
            yield event.plain_result(
                "❌ 格式错误！\n正确格式：发送群 <群号> <消息>\n"
                "示例：发送群 961487518 大家好\n"
                "多个群号用空格分隔：发送群 111 222 我是消息\n"
                "一键通知全群：通知 <消息>"
            )
            return

        args = match.group(1).strip()
        if not args:
            yield event.plain_result(
                "❌ 格式错误！\n正确格式：发送群 <群号> <消息>"
            )
            return

        parts = args.split()
        group_ids = []
        message_start = 0

        for i, part in enumerate(parts):
            if part.isdigit():
                group_ids.append(int(part))
            else:
                message_start = i
                break
        else:
            message_start = len(parts)

        if not group_ids:
            yield event.plain_result(
                "❌ 未找到有效的群号！\n正确格式：发送群 <群号> <消息>"
            )
            return

        text_msg = (
            " ".join(parts[message_start:]) if message_start < len(parts) else ""
        )
        full_msg = self._build_full_message(event, text_msg)
        _debug_log(f"send_group: text_msg='{text_msg}', full_msg='{full_msg}'")
        has_image = bool(full_msg and "[CQ:image" in full_msg)
        has_video = bool(full_msg and "[CQ:video" in full_msg)

        if not full_msg:
            yield event.plain_result(
                "❌ 未找到要发送的消息内容或图片！\n正确格式：发送群 <群号> <消息>"
            )
            return

        session_id = self._get_session_id(event)
        if session_id in self._running_sessions:
            yield event.plain_result(
                "⚠️ 您已有正在进行的发送任务，请等待完成或发送「停止发送」"
            )
            return

        self._running_sessions.add(session_id)
        self._cancel_flags[session_id] = False

        hint = " 📷含图片" if has_image else " 🎬含视频" if has_video else ""
        yield event.plain_result(
            f"🔄 正在向 {len(group_ids)} 个通知送消息{hint}...\n"
            f"💡 如需中途停止请发送：停止发送"
        )

        try:
            success_count, fail_count, fail_groups, cancelled = (
                await self._do_send_loop(event, group_ids, full_msg)
            )
        finally:
            self._running_sessions.discard(session_id)
            self._cancel_flags.pop(session_id, None)

        self._update_stats(success_count, fail_count, cancelled)
        yield event.plain_result(
            self._build_result_msg(
                len(group_ids), success_count, fail_count,
                fail_groups, cancelled, has_image, has_video,
            )
        )

    # ==================================================================
    #  命令：通知（全群）【v2.1.0 关键升级】
    # ==================================================================
    #  支持：
    #  1. 文字+多图按发送顺序混合排列（无关键词时）
    #  2. 关键词筛选时用传统方式，避免关键词泄露
    #  3. 纯图片通知（通知 + 无文字 + 仅图片）
    # ==================================================================

    @filter.command("通知", alias={"群发"})
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def send_all_groups(self, event: AstrMessageEvent):
        """一键通知到所有群。格式: 通知 <消息> [+多图] [关键词:xxx]

        v2.1.0: 文字+多图按发送顺序混合排列。
        """
        raw_text = event.get_message_str().strip()
        text = raw_text
        session_id = self._get_session_id(event)

        # 解析关键词过滤
        keyword = None
        kw_match = re.search(r"\s关键词[:：]([\s\S]+?)$", text)
        if kw_match:
            keyword = kw_match.group(1).strip()
            text = text[: kw_match.start()]

        # 检查命令格式（支持纯图片通知：通知 + 无文字 + 仅图片）
        # 使用 re.DOTALL 让 . 也能匹配换行符，支持多行消息
        match = re.match(r"^(?:通知|群发)(\s+[\s\S]*)?$", text)
        if not match:
            hint = ""
            if keyword and not match:
                hint = "\n💡 你使用了关键词筛选但没有消息内容"
            yield event.plain_result(
                "❌ 格式错误！\n正确格式：通知 <消息>\n"
                "示例：通知 大家好，这是通知消息\n"
                "支持同时发送多张图片，文字和图片按顺序排列\n"
                "支持按关键词筛选群：通知 消息 关键词:测试"
                f"{hint}"
            )
            return

        text_msg = match.group(1).strip() if match.group(1) else ""

        # === v2.1.0: 保留顺序构建消息 ===
        if keyword:
            # 【修复】有关键词筛选时，用传统方式构建消息
            # 否则关键词字串"关键词:xxx"会泄露到通知消息内容中
            full_msg = self._build_full_message(event, text_msg)
            _debug_log(f"group_all[with keyword]: text_msg='{text_msg}', full_msg='{full_msg}'")
            has_image = bool(full_msg and "[CQ:image" in full_msg)
            has_video = bool(full_msg and "[CQ:video" in full_msg)
        else:
            # 无关键词时，遍历消息链保留原始顺序（文字+多图混合排列）
            full_msg, has_image, has_video = self._build_preserved_message(event, "通知")
            _debug_log(f"group_all[no keyword]: full_msg='{full_msg}', has_image={has_image}, has_video={has_video}")

        if not full_msg:
            yield event.plain_result(
                "❌ 未找到要发送的消息内容或图片！\n正确格式：通知 <消息>"
            )
            return

        yield event.plain_result("🔄 正在读取群列表，请稍候...")
        try:
            groups = await self._get_groups(event)
        except Exception as e:
            yield event.plain_result(f"❌ 获取群列表失败: {e}")
            return

        if not groups:
            yield event.plain_result("❌ 机器人没有加入任何群聊。")
            return

        # ---- 名单过滤 ----
        mode = self.cfg.get("mode", "blacklist")
        group_ids = []
        group_map: Dict[int, str] = {}

        for g in groups:
            gid = g.get("group_id") or g.get("id")
            if not gid:
                continue
            gid_int = int(gid)
            gname = self._get_group_name(g)

            if keyword and keyword.lower() not in gname.lower() and keyword not in str(gid):
                continue

            if mode == "blacklist":
                skip_ids = self._load_blacklist()
                if str(gid) not in skip_ids:
                    group_ids.append(gid_int)
                    group_map[gid_int] = gname
            elif mode == "whitelist":
                allow_ids = self._load_whitelist()
                if str(gid) in allow_ids:
                    group_ids.append(gid_int)
                    group_map[gid_int] = gname

        skip_count = len(groups) - len(group_ids)
        mode_name = "白名单" if mode == "whitelist" else "黑名单"

        if not group_ids:
            yield event.plain_result(
                f"❌ 没有符合条件的群（{mode_name}过滤后为空）。"
            )
            return

        if session_id in self._running_sessions:
            yield event.plain_result(
                "⚠️ 您已有正在进行的发送任务，请等待完成或发送「停止发送」"
            )
            return

        # ---- 发送前预览确认 ----
        if self.cfg.get("confirm_before_send", True):
            self._confirm_flags[session_id] = None

            preview_lines = [
                f"📋 即将向以下 {len(group_ids)} 个通知送消息："
            ]
            show_count = min(20, len(group_ids))
            for i, gid in enumerate(group_ids[:show_count]):
                gname = group_map.get(gid, "")
                preview_lines.append(
                    f"  {i+1}. {gid} ({gname})" if gname else f"  {i+1}. {gid}"
                )
            if len(group_ids) > show_count:
                preview_lines.append(f"  ... 等{len(group_ids)}个群")
            preview_lines.append("")
            preview_lines.append("✅ 输入「确认发送」开始发送")
            preview_lines.append("❌ 输入「取消发送」或「停止发送」取消操作")
            preview_lines.append(
                f"💡 {mode_name}模式，已跳过 {skip_count} 个群"
            )
            yield event.plain_result("\n".join(preview_lines))

            try:
                resp = await self._wait_user_confirm(event, timeout=60)
                self._confirm_flags.pop(session_id, None)
                if resp is None:
                    yield event.plain_result("⏰ 等待超时，已取消发送。")
                    return
                if not resp:
                    yield event.plain_result("❌ 已取消发送。")
                    return
            except Exception as e:
                logger.error(f"等待确认出错: {e}")
                self._confirm_flags.pop(session_id, None)
                yield event.plain_result("❌ 确认过程出错，已取消发送。")
                return

        self._running_sessions.add(session_id)
        self._cancel_flags[session_id] = False

        hint = " 📷含多图" if has_image else " 🎬含视频" if has_video else ""
        kw_hint = f" [关键词:{keyword}]" if keyword else ""
        yield event.plain_result(
            f"🔄 共读取到 {len(groups)} 个群，跳过 {skip_count} 个\n"
            f"📨 即将向 {len(group_ids)} 个通知送消息{hint}{kw_hint}...\n"
            f"💡 如需中途停止请发送：停止发送"
        )

        try:
            success_count, fail_count, fail_groups, cancelled = (
                await self._do_send_loop(event, group_ids, full_msg, group_map)
            )
        finally:
            self._running_sessions.discard(session_id)
            self._cancel_flags.pop(session_id, None)

        self._update_stats(success_count, fail_count, cancelled)
        yield event.plain_result(
            self._build_result_msg(
                len(group_ids), success_count, fail_count,
                fail_groups, cancelled, has_image, has_video,
            )
        )

    # ==================================================================
    #  用户确认机制
    # ==================================================================

    async def _wait_user_confirm(self, event: AstrMessageEvent,
                                  timeout: int = 60) -> Optional[bool]:
        """等待用户确认/取消

        支持「确认发送」「取消发送」「停止发送」三种退出方式。
        返回 True=确认, False=取消, None=超时
        """
        session_id = self._get_session_id(event)

        start = time.time()
        while time.time() - start < timeout:
            await asyncio.sleep(0.5)

            if self._cancel_flags.get(session_id, False):
                self._confirm_flags.pop(session_id, None)
                self._cancel_flags.pop(session_id, None)
                return False

            flag = self._confirm_flags.get(session_id)
            if flag is True:
                self._confirm_flags.pop(session_id, None)
                return True
            elif flag is False:
                self._confirm_flags.pop(session_id, None)
                return False

        self._confirm_flags.pop(session_id, None)
        return None

    # ==================================================================
    #  命令：确认发送 / 取消发送
    # ==================================================================

    @filter.command("确认发送")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def confirm_send(self, event: AstrMessageEvent):
        """确认进行通知"""
        session_id = self._get_session_id(event)
        if session_id not in self._confirm_flags or self._confirm_flags[session_id] is not None:
            yield event.plain_result("❌ 当前没有待确认的通知操作。")
            return
        self._confirm_flags[session_id] = True
        yield event.plain_result("✅ 已确认，开始发送...")

    @filter.command("取消发送")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def cancel_confirm(self, event: AstrMessageEvent):
        """取消通知（确认阶段或发送中）"""
        session_id = self._get_session_id(event)

        if session_id in self._confirm_flags and self._confirm_flags[session_id] is None:
            self._confirm_flags[session_id] = False
            yield event.plain_result("❌ 已取消发送。")
            return

        if session_id in self._cancel_flags or session_id in self._running_sessions:
            self._cancel_flags[session_id] = True
            yield event.plain_result("⏹️ 正在停止发送...")
            return

        yield event.plain_result("❌ 当前没有待取消的操作。")

    # ==================================================================
    #  命令：通知预览
    # ==================================================================

    @filter.command("通知预览", alias={"群发预览"})
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def preview_send(self, event: AstrMessageEvent):
        """预览通知目标群列表"""
        text = event.get_message_str().strip()

        keyword = None
        kw_match = re.search(r"\s关键词[:：]([\s\S]+?)$", text)
        if kw_match:
            keyword = kw_match.group(1).strip()
            text = text[: kw_match.start()]

        msg_match = re.match(r"^(?:通知预览|群发预览)\s*([\s\S]*)$", text)
        msg_content = msg_match.group(1).strip() if msg_match else ""

        try:
            groups = await self._get_groups(event)
        except Exception as e:
            yield event.plain_result(f"❌ 获取群列表失败: {e}")
            return

        if not groups:
            yield event.plain_result("❌ 机器人没有加入任何群聊。")
            return

        mode = self.cfg.get("mode", "blacklist")
        target_list = []
        skipped = 0

        for g in groups:
            gid = g.get("group_id") or g.get("id")
            if not gid:
                continue
            gname = self._get_group_name(g)

            if keyword and keyword.lower() not in gname.lower() and keyword not in str(gid):
                continue

            if mode == "blacklist":
                skip_ids = self._load_blacklist()
                if str(gid) in skip_ids:
                    skipped += 1
                    continue
            elif mode == "whitelist":
                allow_ids = self._load_whitelist()
                if str(gid) not in allow_ids:
                    skipped += 1
                    continue

            target_list.append((int(gid), gname))

        mode_name = "白名单" if mode == "whitelist" else "黑名单"
        kw_hint = f"（关键词: {keyword}）" if keyword else ""

        lines = [
            f"📋 通知预览 {kw_hint}".strip(),
            f"📊 符合条件的群: {len(target_list)} 个"
            f"（已跳过 {skipped} 个）[{mode_name}模式]",
            "",
        ]

        if target_list:
            show_count = min(30, len(target_list))
            for i, (gid, gname) in enumerate(target_list[:show_count]):
                lines.append(
                    f"  {i+1}. {gid} ({gname})" if gname else f"  {i+1}. {gid}"
                )
            if len(target_list) > show_count:
                lines.append(f"  ... 等{len(target_list)}个群")
            if msg_content:
                lines.append("")
                lines.append(
                    f"💬 消息预览: {msg_content[:50]}"
                    f"{'...' if len(msg_content) > 50 else ''}"
                )

        lines.append("")
        lines.append("💡 确认后使用「通知 <消息>」发送")
        yield event.plain_result("\n".join(lines))

    # ==================================================================
    #  命令：停止发送
    # ==================================================================

    @filter.command("停止发送")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def stop_sending(self, event: AstrMessageEvent):
        """停止正在进行的通知任务（确认阶段或发送中均有效）"""
        session_id = self._get_session_id(event)

        # 确认阶段：直接取消
        if session_id in self._confirm_flags and self._confirm_flags[session_id] is None:
            self._confirm_flags[session_id] = False
            yield event.plain_result("⏹️ 已停止发送。")
            return

        # 发送阶段：设置取消标志
        if session_id in self._cancel_flags or session_id in self._running_sessions:
            self._cancel_flags[session_id] = True
            yield event.plain_result("⏹️ 正在停止发送...")
            return

        yield event.plain_result("❌ 当前没有正在进行的通知任务。")

    # ==================================================================
    #  命令：屏蔽群
    # ==================================================================
    # ==================================================================
    #  命令：屏蔽群
    # ==================================================================

    @filter.command("屏蔽群")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def shield_group(self, event: AstrMessageEvent):
        """将群加入屏蔽列表。格式: 屏蔽群 <群号> [群号2 ...]"""
        text = event.get_message_str().strip()

        match = re.match(r"^屏蔽群\s+(.+)$", text)
        if not match:
            yield event.plain_result(
                "❌ 格式错误！\n正确格式：屏蔽群 <群号>\n"
                "示例：屏蔽群 766637223\n"
                "可同时屏蔽多个：屏蔽群 123456 789012"
            )
            return

        ids_str = match.group(1).strip()
        new_ids: Set[str] = set()
        invalid = []
        for part in ids_str.split():
            part = part.strip()
            if part.isdigit():
                new_ids.add(part)
            else:
                invalid.append(part)

        if not new_ids:
            yield event.plain_result("❌ 未找到有效的群号！")
            return

        current = self._load_blacklist()
        before_count = len(current)
        current.update(new_ids)
        if self._save_blacklist(current):
            added = len(current) - before_count
            warn = ""
            if invalid:
                warn = f"\n⚠️ 忽略无效群号: {'、'.join(invalid)}"
            yield event.plain_result(
                f"✅ 已屏蔽 {added} 个群！\n"
                f"📋 当前屏蔽总数: {len(current)} 个{warn}"
            )
        else:
            yield event.plain_result("❌ 保存黑名单失败，请检查插件目录权限。")

    # ==================================================================
    #  命令：解除屏蔽群
    # ==================================================================

    @filter.command("解除屏蔽群")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def unshield_group(self, event: AstrMessageEvent):
        """将群移出屏蔽列表。格式: 解除屏蔽群 <群号> [群号2 ...]"""
        text = event.get_message_str().strip()

        match = re.match(r"^解除屏蔽群\s+(.+)$", text)
        if not match:
            yield event.plain_result(
                "❌ 格式错误！\n正确格式：解除屏蔽群 <群号>\n"
                "示例：解除屏蔽群 766637223\n"
                "可同时解除多个：解除屏蔽群 123456 789012"
            )
            return

        ids_str = match.group(1).strip()
        remove_ids: Set[str] = set()
        invalid = []
        for part in ids_str.split():
            part = part.strip()
            if part.isdigit():
                remove_ids.add(part)
            else:
                invalid.append(part)

        if not remove_ids:
            yield event.plain_result("❌ 未找到有效的群号！")
            return

        current = self._load_blacklist()
        existed = remove_ids & current
        not_existed = remove_ids - current
        current -= remove_ids

        if self._save_blacklist(current):
            lines = []
            if existed:
                lines.append(
                    f"✅ 已解除屏蔽 {len(existed)} 个群：{'、'.join(existed)}"
                )
            if not_existed:
                lines.append(
                    f"⚠️ 以下群号不在屏蔽列表中：{'、'.join(not_existed)}"
                )
            if invalid:
                lines.append(f"⚠️ 忽略无效群号: {'、'.join(invalid)}")
            lines.append(f"📋 当前屏蔽总数: {len(current)} 个")
            yield event.plain_result("\n".join(lines))
        else:
            yield event.plain_result("❌ 保存黑名单失败，请检查插件目录权限。")

    # ==================================================================
    #  命令：查看屏蔽列表
    # ==================================================================

    @filter.command("查看屏蔽列表")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def list_blacklist(self, event: AstrMessageEvent):
        """查看当前屏蔽群列表"""
        current = self._load_blacklist()
        if not current:
            yield event.plain_result("📋 当前没有屏蔽任何群。")
            return

        groups_list = "、".join(sorted(current))
        yield event.plain_result(
            f"📋 当前屏蔽列表（共 {len(current)} 个群）\n"
            f"🔒 {groups_list}\n\n"
            f"💡 使用「解除屏蔽群 <群号>」移出屏蔽"
        )

    # ==================================================================
    #  命令：白名单模式
    # ==================================================================

    @filter.command("白名单模式")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def switch_to_whitelist(self, event: AstrMessageEvent):
        """切换到白名单模式"""
        self.cfg["mode"] = "whitelist"
        if self._save_config():
            yield event.plain_result(
                "✅ 已切换到 **白名单模式**！\n"
                "💡 只有白名单中的群才会收到通知消息。\n"
                "使用「添加白名单 <群号>」添加群。\n"
                "使用「查看白名单」查看当前白名单。"
            )
        else:
            yield event.plain_result("❌ 保存配置失败。")

    @filter.command("黑名单模式")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def switch_to_blacklist(self, event: AstrMessageEvent):
        """切换到黑名单模式"""
        self.cfg["mode"] = "blacklist"
        if self._save_config():
            yield event.plain_result(
                "✅ 已切换到 **黑名单模式**！\n"
                "💡 屏蔽列表中的群不会收到通知消息。\n"
                "使用「屏蔽群 <群号>」屏蔽群。\n"
                "使用「查看屏蔽列表」查看当前屏蔽列表。"
            )
        else:
            yield event.plain_result("❌ 保存配置失败。")

    # ==================================================================
    #  命令：查看/管理白名单
    # ==================================================================

    @filter.command("查看白名单")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def list_whitelist(self, event: AstrMessageEvent):
        """查看白名单"""
        current = self._load_whitelist()
        if not current:
            yield event.plain_result(
                "📋 当前白名单为空。\n"
                "💡 使用「添加白名单 <群号>」添加群到白名单。\n"
                "💡 然后使用「白名单模式」切换到白名单模式。"
            )
            return

        groups_list = "、".join(sorted(current))
        yield event.plain_result(
            f"📋 当前白名单（共 {len(current)} 个群）\n"
            f"✅ {groups_list}\n\n"
            f"💡 使用「移除白名单 <群号>」移出白名单"
        )

    @filter.command("添加白名单")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def add_whitelist(self, event: AstrMessageEvent):
        """添加群到白名单"""
        text = event.get_message_str().strip()
        # 去掉开头的 @bot（支持各种格式的at）
        text = re.sub(r'^@\S+\s*', '', text).strip()
        logger.debug(f"add_whitelist received: raw_len={len(event.get_message_str())}, cleaned_len={len(text)}, text={text[:50]}...")
        match = re.match(r"^添加白名单\s+(.+)$", text)
        if not match:
            yield event.plain_result(
                "❌ 格式错误！\n正确格式：添加白名单 <群号> [群号2 ...]"
            )
            return

        ids_str = match.group(1).strip()
        new_ids: Set[str] = set()
        invalid = []
        for part in ids_str.split():
            if part.isdigit():
                new_ids.add(part)
            else:
                invalid.append(part)

        if not new_ids:
            yield event.plain_result("❌ 未找到有效的群号！")
            return

        current = self._load_whitelist()
        before_count = len(current)
        current.update(new_ids)
        if self._save_whitelist(current):
            added = len(current) - before_count
            warn = ""
            if invalid:
                warn = f"\n⚠️ 忽略无效群号: {'、'.join(invalid)}"
            yield event.plain_result(
                f"✅ 已添加 {added} 个群到白名单！\n"
                f"📋 当前白名单总数: {len(current)} 个{warn}\n"
                f"💡 使用「白名单模式」切换到白名单模式生效"
            )
        else:
            yield event.plain_result("❌ 保存白名单失败。")

    @filter.command("移除白名单")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def remove_whitelist(self, event: AstrMessageEvent):
        """从白名单移除群"""
        text = event.get_message_str().strip()
        match = re.match(r"^移除白名单\s+(.+)$", text)
        if not match:
            yield event.plain_result(
                "❌ 格式错误！\n正确格式：移除白名单 <群号> [群号2 ...]"
            )
            return

        ids_str = match.group(1).strip()
        remove_ids: Set[str] = set()
        invalid = []
        for part in ids_str.split():
            if part.isdigit():
                remove_ids.add(part)
            else:
                invalid.append(part)

        if not remove_ids:
            yield event.plain_result("❌ 未找到有效的群号！")
            return

        current = self._load_whitelist()
        existed = remove_ids & current
        not_existed = remove_ids - current
        current -= remove_ids

        if self._save_whitelist(current):
            lines = []
            if existed:
                lines.append(
                    f"✅ 已从白名单移除 {len(existed)} 个群：{'、'.join(existed)}"
                )
            if not_existed:
                lines.append(
                    f"⚠️ 以下群号不在白名单中：{'、'.join(not_existed)}"
                )
            if invalid:
                lines.append(f"⚠️ 忽略无效群号: {'、'.join(invalid)}")
            lines.append(f"📋 当前白名单总数: {len(current)} 个")
            yield event.plain_result("\n".join(lines))
        else:
            yield event.plain_result("❌ 保存白名单失败。")

    # ==================================================================
    #  命令：通知设置
    # ==================================================================

    @filter.command("通知设置", alias={"群发设置"})
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def show_config(self, event: AstrMessageEvent):
        """查看/修改通知设置。格式: 通知设置 [参数] [值]"""
        text = event.get_message_str().strip()

        if text.strip() in ("通知设置", "群发设置"):
            lines = ["📋 当前通知设置：", ""]
            for key, val in self.cfg.items():
                lines.append(f"  \u2022 {key} = {val}")
            lines.append("")
            lines.append("💡 修改设置：通知设置 <参数名> <值>")
            lines.append("💡 示例：通知设置 delay 0.5")
            lines.append("💡 示例：通知设置 max_concurrent 3")
            lines.append("💡 示例：通知设置 auto_retry true")
            yield event.plain_result("\n".join(lines))
            return

        match = re.match(r"^(?:通知设置|群发设置)\s+(\S+)\s+(.+)$", text)
        if not match:
            yield event.plain_result(
                "❌ 格式错误！\n正确格式：通知设置 <参数名> <值>\n"
                "使用「通知设置」查看所有可配置项"
            )
            return

        key = match.group(1).strip()
        value_str = match.group(2).strip()

        allowed_keys = [
            "delay", "max_concurrent", "retry_times", "retry_delay",
            "send_timeout", "auto_retry", "confirm_before_send",
            "show_group_name", "anti_shield", "anti_shield_len", "anti_shield_type",
            "mode", "max_message_length",
        ]

        if key not in allowed_keys:
            yield event.plain_result(
                f"❌ 不支持修改「{key}」\n"
                f"✅ 支持修改：{'、'.join(allowed_keys)}"
            )
            return

        try:
            if key in ("auto_retry", "confirm_before_send", "show_group_name", "anti_shield"):
                if value_str.lower() in ("true", "yes", "1", "是", "开启", "开"):
                    self.cfg[key] = True
                elif value_str.lower() in ("false", "no", "0", "否", "关闭", "关"):
                    self.cfg[key] = False
                else:
                    yield event.plain_result("❌ 请输入 true/false 或 开启/关闭")
                    return
            elif key == "anti_shield_type":
                val = value_str.lower()
                if val not in ("mixed", "digits", "letters"):
                    yield event.plain_result("❌ anti_shield_type 只能为 mixed / digits / letters")
                    return
                self.cfg[key] = val
            elif key == "anti_shield_len":
                val = int(value_str)
                if val < 1 or val > 32:
                    yield event.plain_result("❌ anti_shield_len 需在 1~32 之间")
                    return
                self.cfg[key] = val
            elif key == "mode":
                val = value_str.lower()
                if val not in ("blacklist", "whitelist"):
                    yield event.plain_result("❌ mode 只能为 blacklist 或 whitelist")
                    return
                self.cfg[key] = val
            elif key in ("delay", "retry_delay", "send_timeout"):
                self.cfg[key] = float(value_str)
            elif key in ("max_concurrent", "retry_times", "max_message_length"):
                val = int(value_str)
                if key == "max_concurrent" and val < 1:
                    yield event.plain_result("❌ max_concurrent 不能小于1")
                    return
                if key == "max_message_length" and val < 100:
                    yield event.plain_result("❌ max_message_length 不能小于100")
                    return
                self.cfg[key] = val
        except ValueError:
            yield event.plain_result(
                f"❌ 无法将「{value_str}」转换为有效值"
            )
            return

        if self._save_config():
            yield event.plain_result(f"✅ 已设置 {key} = {self.cfg[key]}")
        else:
            yield event.plain_result("❌ 保存配置失败。")

    # ==================================================================
    #  命令：发送统计
    # ==================================================================

    @filter.command("发送统计")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def show_stats(self, event: AstrMessageEvent):
        """查看发送统计"""
        stats = self._load_stats()
        lines = [
            "📊 通知统计报告",
            f"━━━━━━━━━━━━━━━━━━",
            f"📨 总发送次数: {stats.total_sent} 次",
            f"✅ 成功: {stats.total_success}",
            f"❌ 失败: {stats.total_fail}",
            f"⏹️ 被取消: {stats.total_cancelled} 次",
        ]
        if stats.total_sent > 0:
            rate = stats.total_success / stats.total_sent * 100
            lines.append(f"📈 成功率: {rate:.1f}%")
        if stats.last_send_time:
            lines.append(f"🕐 最后发送: {stats.last_send_time}")
        lines.append("")
        lines.append("💡 重置统计请发送：重置发送统计")
        yield event.plain_result("\n".join(lines))

    @filter.command("重置发送统计")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def reset_stats(self, event: AstrMessageEvent):
        """重置发送统计"""
        self._save_stats(SendStats())
        yield event.plain_result("✅ 发送统计已重置。")

    # ==================================================================
    #  命令：通知帮助
    # ==================================================================

    @filter.command("通知帮助", alias={"群发帮助"})
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def help_cmd(self, event: AstrMessageEvent):
        """查看通知插件帮助"""
        lines = [
            "📚 通知插件 v2.3.3 帮助",
            "━━━━━━━━━━━━━━━━━━━━",
            "",
            "📤 发送消息",
            "  \u2022 通知 <消息> [+多图]             \u2014 全群通知（文字+多图按顺序混合）",
            "  \u2022 发送群 <群号...> <消息>         \u2014 发送到指定群",
            "  \u2022 通知预览 [关键词:xxx]           \u2014 预览发送目标",
            "",
            "📷 多图混合（v2.1.0 新特性）",
            "  \u2022 文字和多张图片按发送顺序排列",
            "  \u2022 例如：文字A + 图片1 + 文字B + 图片2",
            "  \u2192 通知出去也是：文字A 图片1 文字B 图片2",
            "",
            "💬 转发聊天记录（v2.2.0 新特性）",
            "  \u2022 支持附带合并转发消息一起发送",
            "  \u2022 通知 / 发送群 后面直接带上合并转发即可",
            "",
            "⏹️ 发送控制",
            "  \u2022 确认发送 / 取消发送              \u2014 确认/取消阶段",
            "  \u2022 停止发送                         \u2014 发送中停止",
            "",
            "🛡️ 名单管理",
            "  \u2022 白名单模式 / 黑名单模式          \u2014 切换模式",
            "  \u2022 屏蔽群 / 解除屏蔽群              \u2014 管理黑名单",
            "  \u2022 添加白名单 / 移除白名单          \u2014 管理白名单",
            "  \u2022 查看屏蔽列表 / 查看白名单        \u2014 查看列表",
            "",
            "⚙️ 设置",
            "  \u2022 通知设置                         \u2014 查看/修改配置",
            "  \u2022 发送统计                         \u2014 查看统计数据",
            "",
            "💡 支持关键词筛选：通知 消息 关键词:测试",
        ]
        yield event.plain_result("\n".join(lines))
