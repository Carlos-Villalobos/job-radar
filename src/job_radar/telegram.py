"""Telegram transport (Bot API over HTTPS). It only sends and receives: the logic lives in digest.py and bot.py.

The token is part of the API URL, so it is never printed: errors only show the method and the code.
"""
from pathlib import Path

import requests

API = "https://api.telegram.org/bot{token}/{method}"


class TelegramError(RuntimeError):
    pass


class Telegram:
    def __init__(self, token: str | None, thread_id: str | None = None):
        if not token:
            raise TelegramError("TELEGRAM_BOT_TOKEN is missing in .env")
        self._token = token
        self.thread_id = thread_id   # topic of a group with topics: everything it sends goes there
        self._session = requests.Session()

    def reset(self) -> None:
        """New connection to Telegram: after several failures in a row the old one may be unusable."""
        self._session.close()
        self._session = requests.Session()

    def _in_thread(self, params: dict) -> dict:
        return {**params, "message_thread_id": self.thread_id} if self.thread_id else params

    def call(self, method: str, params: dict, http_timeout: float = 30):
        try:
            response = self._session.post(API.format(token=self._token, method=method), json=params,
                                          timeout=http_timeout)
            data = response.json()
        except (requests.RequestException, ValueError) as e:
            raise TelegramError(f"{method}: {type(e).__name__}") from None   # without the URL (it carries the token)
        if not data.get("ok"):
            raise TelegramError(f"{method}: {data.get('error_code')} {data.get('description')}")
        return data["result"]

    def send_message(self, chat_id, text: str, keyboard: list | None = None) -> dict:
        params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                  "link_preview_options": {"is_disabled": True}}
        if keyboard:
            params["reply_markup"] = {"inline_keyboard": keyboard}
        return self.call("sendMessage", self._in_thread(params))

    def edit_keyboard(self, chat_id, message_id: int, keyboard: list) -> dict:
        return self.call("editMessageReplyMarkup", {"chat_id": chat_id, "message_id": message_id,
                                                    "reply_markup": {"inline_keyboard": keyboard}})

    def edit_message(self, chat_id, message_id: int, text: str, keyboard: list | None = None) -> dict:
        params = {"chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": "HTML",
                  "link_preview_options": {"is_disabled": True}, "reply_markup": {"inline_keyboard": keyboard or []}}
        return self.call("editMessageText", params)

    def send_document(self, chat_id, filename: str, data: bytes, caption: str = "") -> dict:
        try:
            response = self._session.post(API.format(token=self._token, method="sendDocument"),
                                          data=self._in_thread({"chat_id": chat_id, "caption": caption}),
                                          files={"document": (filename, data)}, timeout=60)
            result = response.json()
        except (requests.RequestException, ValueError) as e:
            raise TelegramError(f"sendDocument: {type(e).__name__}") from None
        if not result.get("ok"):
            raise TelegramError(f"sendDocument: {result.get('error_code')} {result.get('description')}")
        return result["result"]

    def send_photo(self, chat_id, path: str, caption: str = "") -> dict:
        try:
            with open(path, "rb") as f:
                response = self._session.post(API.format(token=self._token, method="sendPhoto"),
                                              data=self._in_thread({"chat_id": chat_id, "caption": caption[:1000]}),
                                              files={"photo": f}, timeout=60)
            result = response.json()
        except (requests.RequestException, ValueError, OSError) as e:
            raise TelegramError(f"sendPhoto: {type(e).__name__}") from None
        if not result.get("ok"):   # very tall screenshots: Telegram rejects them as a photo, so they go as a document
            with open(path, "rb") as f:
                return self.send_document(chat_id, Path(path).name, f.read(), caption)
        return result["result"]

    def download(self, file_id: str) -> bytes:
        """File sent to the bot (e.g. your CV). 20 MB at most through the Bot API."""
        path = self.call("getFile", {"file_id": file_id})["file_path"]
        try:
            r = self._session.get(f"https://api.telegram.org/file/bot{self._token}/{path}", timeout=60)
            r.raise_for_status()
        except requests.RequestException as e:
            raise TelegramError(f"getFile: {type(e).__name__}") from None
        return r.content

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})

    def get_updates(self, offset: int | None = None, timeout: int = 30) -> list[dict]:
        """Long polling: Telegram keeps the request open up to `timeout` s if there is nothing new."""
        params = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            params["offset"] = offset
        return self.call("getUpdates", params, http_timeout=timeout + 10)

    def set_commands(self, commands: list[tuple[str, str]], chat_id=None) -> None:
        # An old menu of a narrower scope (private chats, your chat) hides the general one: those are deleted
        scopes = [{"type": "all_private_chats"}] + ([{"type": "chat", "chat_id": chat_id}] if chat_id else [])
        for scope in scopes:
            self.call("deleteMyCommands", {"scope": scope})
        self.call("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in commands]})
