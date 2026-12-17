"""BindMixin：从 main.py 拆出的处理函数。"""

from __future__ import annotations

from ..core.constants import (  # noqa: F401
    GROUP_QR_WARNING,
    NO_BINDING_TEXT,
    QR_POLL_INTERVAL,
    QR_PROMPT,
    QR_TIMEOUT,
)
from ..core.hypergryph import HypergryphError
from ..core.skland import SklandError
from ..core.skland import UserBinding
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.event import filter
from astrbot.api.message_components import Image
from astrbot.api.message_components import Plain
from typing import Any
import asyncio
import base64
import io
import qrcode
import time


class BindMixin:
    @staticmethod
    def _qr_png(data: str) -> bytes:
        """Render arbitrary text as a PNG QR code.

        The Skland login URL uses the ``hypergryph://`` custom scheme, so it has
        to be shown as an image rather than sent as a link.

        Args:
            data: Payload to encode.

        Returns:
            PNG image bytes.
        """
        qr = qrcode.QRCode(box_size=8, border=2)
        qr.add_data(data)
        qr.make(fit=True)
        buffer = io.BytesIO()
        qr.make_image(fill_color="black", back_color="white").save(buffer, format="PNG")
        return buffer.getvalue()

    async def _user_key(self, event: AstrMessageEvent) -> str:
        """Resolve the binding-store key for this event.

        Native NapCat uses the QQ number directly.  The new QQ-official bot
        uses an openid, so fall back to the migrated roster mapping and reuse
        the existing QQ-keyed binding.
        """
        raw = str(event.get_sender_id())
        user = await self.store.get_user(raw)
        if user and user.get("bindings"):
            return raw
        qq = self._roster_qq(raw)
        if qq:
            mapped = await self.store.get_user(qq)
            if mapped and mapped.get("bindings"):
                return qq
        return raw

    async def _resolve_binding(
        self, event: AstrMessageEvent
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Look up the caller's current account and primary role.

        Args:
            event: Incoming message event.

        Returns:
            Tuple of the user record and the primary binding, or ``None`` when
            the caller has no usable binding.
        """
        user = await self.store.get_user(await self._user_key(event))
        if not user or not user.get("bindings"):
            return None
        primary = str(user.get("primary_uid") or "")
        binding = next(
            (b for b in user["bindings"] if str(b.get("uid")) == primary),
            user["bindings"][0],
        )
        return user, binding

    async def _complete_binding(
        self, user_key: str, token: str, umo: str = ""
    ) -> str | None:
        """Validate a passport token and persist the resulting bindings.

        The token is exercised through the real authorization chain rather than
        the lightweight account endpoint, so a token that cannot actually read
        game data is rejected up front.

        Args:
            user_key: Platform user identifier.
            token: Hypergryph passport token.
            umo: Session that initiated the binding, stored for later pushes.

        Returns:
            A user facing error message, or ``None`` on success.
        """
        try:
            authorization = await self.skland.get_authorization(token)
            cred = await self.skland.get_credential(authorization)
            bindings = await self.skland.get_binding_list(cred)
            endfield_roles = await self.skland.get_endfield_roles(cred)
        except SklandError as exc:
            return f"绑定失败：{exc}"
        if not bindings and not endfield_roles:
            return (
                "该账号下没有找到明日方舟或终末地角色，"
                "请确认已在森空岛绑定角色后重试。"
            )

        limit = int(self.config.get("max_bindings", 5) or 0)
        truncated = False
        if limit and len(bindings) > limit:
            bindings = bindings[:limit]
            truncated = True

        nickname = (
            bindings[0].nickname
            if bindings
            else str((endfield_roles[0] or {}).get("nick_name") or "")
        )
        await self.store.upsert_auth(
            user_key,
            token,
            nickname,
            [binding.to_dict() for binding in bindings],
            umo=umo,
            endfield_roles=endfield_roles,
        )
        suffix = f"（仅保留前 {limit} 个明日方舟角色）" if truncated else ""
        parts = []
        if bindings:
            parts.append(f"{len(bindings)} 个明日方舟角色")
        if endfield_roles:
            parts.append(f"{len(endfield_roles)} 个终末地角色")
        return (
            f"绑定成功，共 {'、'.join(parts)}{suffix}。\n"
            "已兼容终末地签到（测试）。"
        )

    @filter.command("ark绑定")
    async def bind_by_qr(self, event: AstrMessageEvent):
        """Bind an account by scanning a QR code with the Skland app."""
        if not event.is_private_chat():
            event.stop_event()
            yield event.plain_result(
                "为了保护账号隐私，群聊里不发送绑定二维码。\n"
                "请先添加机器人为好友，然后在私聊发送 `/ark绑定` 完成绑定。"
            )
            return
        user_key = await self._user_key(event)
        try:
            qr = await self.hypergryph.create_qr()
        except HypergryphError as exc:
            yield event.plain_result(f"获取二维码失败：{exc}")
            return
        if not qr["scan_id"] or not qr["scan_url"]:
            yield event.plain_result("获取二维码失败，请稍后重试。")
            return

        # A QR code is a credential: in a group anyone reading the chat could
        # scan it first and bind their own account under the sender's id, so the
        # in-group copy says so plainly.
        prompt = QR_PROMPT
        if not event.is_private_chat():
            prompt += GROUP_QR_WARNING
        png = self._qr_png(qr["scan_url"])
        message_id = await self._send_qr_raw(event, png, prompt)
        # Start polling before yielding the fallback result.  The framework
        # consumes an async-generator handler only until its first result in
        # some paths; creating the task after ``yield`` left the QR displayed
        # but never polled, so a successful scan never completed the binding.
        task = asyncio.create_task(
            self._poll_qr_login(
                user_key,
                qr["scan_id"],
                event.unified_msg_origin,
                event,
                message_id,
            )
        )
        self._qr_tasks.add(task)
        task.add_done_callback(self._qr_tasks.discard)
        if message_id is None:
            yield event.chain_result(
                [
                    Plain(prompt),
                    Image.fromBytes(png),
                ]
            )
        else:
            # The QR goes out through the raw platform client, which bypasses
            # AstrMessageEvent.send() and therefore never sets _has_send_oper.
            # Without this the pipeline sees "woken by prefix, nothing sent" and
            # runs the LLM as well, so the group gets a QR plus a second reply.
            event.stop_event()

    async def _send_qr_raw(
        self, event: AstrMessageEvent, png: bytes, prompt: str
    ) -> int | None:
        """Send the QR image and its instructions through the platform client.

        Used to capture the platform message id so the QR can be recalled once it
        is no longer valid. Returns ``None`` when the platform does not support
        this, in which case the caller falls back to a normal reply.

        Args:
            event: Incoming message event.
            png: QR image bytes.
            prompt: Instruction text sent alongside the image.

        Returns:
            The platform message id, or ``None``.
        """
        try:
            if event.get_platform_name() != "aiocqhttp":
                return None
            payload = [
                {
                    "type": "image",
                    "data": {"file": f"base64://{base64.b64encode(png).decode()}"},
                },
                {"type": "text", "data": {"text": prompt}},
            ]
            group_id = event.get_group_id()
            if group_id:
                result = await event.bot.send_group_msg(
                    group_id=int(group_id), message=payload
                )
            else:
                result = await event.bot.send_private_msg(
                    user_id=int(event.get_sender_id()), message=payload
                )
            if result:
                return int(result.get("message_id"))
        except Exception as exc:  # noqa: BLE001 - fall back to a normal reply
            logger.warning("发送二维码失败，改用普通消息: %s", exc)
        return None

    async def _poll_qr_login(
        self,
        user_key: str,
        scan_id: str,
        umo: str,
        event: AstrMessageEvent,
        message_id: int | None,
    ) -> None:
        """Poll a QR login until it is confirmed, rejected or expires.

        Args:
            user_key: Platform user identifier.
            scan_id: QR session identifier.
            umo: Session used to deliver the result.
            event: Original event, used for recalling the QR message.
            message_id: Platform message id of the QR image, if known.
        """
        deadline = time.time() + QR_TIMEOUT
        try:
            while time.time() < deadline:
                await asyncio.sleep(QR_POLL_INTERVAL)
                try:
                    scan_code = await self.hypergryph.poll_qr(scan_id)
                except HypergryphError as exc:
                    await self._notify(umo, f"扫码登录失败：{exc}")
                    return
                if not scan_code:
                    continue
                try:
                    token = await self.hypergryph.get_token_by_scan_code(scan_code)
                except HypergryphError as exc:
                    await self._notify(umo, f"扫码登录失败：{exc}")
                    return
                result = await self._complete_binding(user_key, token, umo)
                await self._notify(umo, result or "扫码绑定成功。")
                return
            await self._notify(umo, "二维码已过期，请重新发送 `/ark绑定`。")
        finally:
            await self._recall(event, message_id)

    @filter.command("ark绑定列表")
    async def list_bindings(self, event: AstrMessageEvent):
        """List every account bound by the caller."""
        user = await self.store.get_user(await self._user_key(event))
        if not user or not user.get("bindings"):
            yield event.plain_result(NO_BINDING_TEXT)
            return
        primary = str(user.get("primary_uid") or "")
        lines = [f"共 {len(user['bindings'])} 个绑定角色："]
        for index, binding in enumerate(user["bindings"], 1):
            uid = str(binding.get("uid") or "")
            mark = " ← 当前" if uid == primary else ""
            lines.append(
                f"{index}. {binding.get('nick_name') or '未知'} · "
                f"{binding.get('channel_name') or '未知服'} · uid ...{uid[-4:]}{mark}"
            )
        lines.append("使用 `/ark切换绑定 <序号>` 或 `/ark删除绑定 <序号>` 管理。")
        yield event.plain_result("\n".join(lines))

    @filter.command("ark切换绑定")
    async def switch_binding(self, event: AstrMessageEvent):
        """Switch the primary role used by data queries."""
        args = self._args(event)
        user_key = await self._user_key(event)
        user = await self.store.get_user(user_key)
        if not user or not user.get("bindings"):
            yield event.plain_result("你还没有绑定账号。")
            return
        index = self._parse_index(args[0] if args else "")
        if index is None or not 0 <= index < len(user["bindings"]):
            yield event.plain_result(
                f"序号无效。请使用 `/ark绑定列表` 查看序号（1-{len(user['bindings'])}）。"
            )
            return
        target = user["bindings"][index]
        await self.store.set_primary(user_key, str(target.get("uid")))
        yield event.plain_result(f"已切换到 {target.get('nick_name') or '未知角色'}。")

    @filter.command("ark删除绑定")
    async def delete_binding(self, event: AstrMessageEvent):
        """Remove one bound role."""
        args = self._args(event)
        user_key = await self._user_key(event)
        user = await self.store.get_user(user_key)
        if not user or not user.get("bindings"):
            yield event.plain_result("你还没有绑定账号。")
            return
        index = self._parse_index(args[0] if args else "")
        if index is None or not 0 <= index < len(user["bindings"]):
            yield event.plain_result(
                f"序号无效。请使用 `/ark绑定列表` 查看序号（1-{len(user['bindings'])}）。"
            )
            return
        target = user["bindings"][index]
        uid = str(target.get("uid"))
        await self.store.delete_binding(user_key, uid)
        remaining = await self.store.get_user(user_key)
        if not remaining:
            yield event.plain_result(
                f"已删除 {target.get('nick_name') or '该角色'}，你已没有绑定账号。"
            )
            return
        yield event.plain_result(f"已删除 {target.get('nick_name') or '该角色'}。")

    @staticmethod
    def _to_binding(entry: dict[str, Any]) -> UserBinding:
        """Convert a stored binding record back into a ``UserBinding``.

        Args:
            entry: Stored binding dictionary.

        Returns:
            The equivalent binding object.
        """
        return UserBinding(
            uid=str(entry.get("uid") or ""),
            game_id=str(entry.get("game_id") or "1"),
            nickname=str(entry.get("nick_name") or ""),
            channel_name=str(entry.get("channel_name") or ""),
        )

    async def _refresh_binding_names(
        self,
        user_key: str,
        user: dict[str, Any],
        cred: Any,
    ) -> None:
        """Refresh stored Arknights nicknames from the current player profile."""
        names: dict[str, str] = {}
        for binding in user.get("bindings") or []:
            uid = str(binding.get("uid") or "")
            if not uid:
                continue
            try:
                info = await self.skland.get_player_info(cred, uid)
            except SklandError as exc:
                logger.debug("[签到] 刷新昵称失败 %s: %s", uid, exc)
                continue
            status = info.get("status") or {}
            name = str(status.get("name") or "").strip()
            if name:
                binding["nick_name"] = name
                names[uid] = name
        if names:
            await self.store.update_binding_names(user_key, names)
